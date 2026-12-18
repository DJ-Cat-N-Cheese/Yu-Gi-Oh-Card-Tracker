"""Art-match embeddings kept on disk (#613).

The index is two files in the scanner debug directory:

* ``art_index.json``: ``schema_version``, the model, ``dim``, ``count``, the
  filenames with their mtimes (``mtimes``, for incremental updates) and the name
  of the vector file. Written last: it commits a build.
* ``art_index-<build id>.npy``: a ``count x dim`` float32 matrix of unit vectors
  (row ``i`` is ``filenames[i]``). A plain ``.npy`` read with ``allow_pickle=False``.

A search maps the matrix in blocks of rows (``numpy.memmap``) and unmaps each
block right away, so resident memory stays flat however many images are indexed.
Repeat searches read the vectors from the OS page cache, not from the disk.
A build streams vectors to disk the same way and never holds them all in RAM.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import uuid
from typing import Any, Iterable, List, Optional, Tuple

import numpy as np

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
META_NAME = "art_index.json"
DTYPE = np.float32
SEARCH_BLOCK_BYTES = 8 * 1024 * 1024  # vectors mapped at once during a search


def unit_vector(raw: Any) -> Optional[np.ndarray]:
    """``raw`` as a flat float32 unit vector, or ``None`` when empty or zero."""
    if raw is None:
        return None
    vec = np.asarray(raw, dtype=DTYPE).reshape(-1)
    if vec.size == 0:
        return None
    norm = float(np.linalg.norm(vec))
    if norm == 0.0 or not np.isfinite(norm):
        return None
    return vec / norm


def top_k(scores: np.ndarray, k: int) -> np.ndarray:
    """Indices of the ``k`` highest scores, best first."""
    n = len(scores)
    k = min(max(1, k), n)
    if k < n:
        idx = np.argpartition(scores, -k)[-k:]
        return idx[np.argsort(scores[idx])[::-1]]
    return np.argsort(scores)[::-1]


def _atomic_write_json(path: str, payload: dict) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".openyugi-art-index-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


class ArtIndex:
    """A read-only, memory-mapped art index. Open one with :meth:`open`."""

    def __init__(self, directory: str, meta: dict, vectors_path: str, data_offset: int):
        self.directory = directory
        self.model: str = meta.get("model", "")
        self.dim: int = int(meta["dim"])
        self.filenames: List[str] = list(meta["filenames"])
        raw_mtimes = meta.get("mtimes")
        self._mtimes: List[Optional[int]] = (list(raw_mtimes) if isinstance(raw_mtimes, list)
                                             and len(raw_mtimes) == len(self.filenames)
                                             else [None] * len(self.filenames))
        self.vectors_path = vectors_path
        self._offset = data_offset

    def __len__(self) -> int:
        return len(self.filenames)

    def __bool__(self) -> bool:
        return bool(self.filenames)

    @classmethod
    def open(cls, directory: str) -> Optional["ArtIndex"]:
        """The committed index in ``directory``, or ``None`` when absent or inconsistent."""
        meta_path = os.path.join(directory, META_NAME)
        if not os.path.exists(meta_path):
            return None
        try:
            with open(meta_path, encoding="utf-8") as f:
                meta = json.load(f)
            if meta.get("schema_version") != SCHEMA_VERSION:
                logger.info(f"Art index {meta_path} has schema {meta.get('schema_version')}; rebuilding")
                return None
            names = meta.get("filenames")
            vec_name = os.path.basename(str(meta.get("vectors", "")))
            if not isinstance(names, list) or not vec_name or int(meta.get("count", -1)) != len(names):
                raise ValueError("filenames, count or vectors missing")
            vectors_path = os.path.join(directory, vec_name)
            with open(vectors_path, "rb") as f:
                version = np.lib.format.read_magic(f)
                read_header = (np.lib.format.read_array_header_1_0 if version == (1, 0)
                               else np.lib.format.read_array_header_2_0)
                shape, fortran, dtype = read_header(f)  # header only: never unpickles
                offset = f.tell()
            if dtype != np.dtype(DTYPE) or fortran or len(shape) != 2:
                raise ValueError(f"unexpected vector layout {dtype} {shape}")
            if shape[0] != len(names) or shape[1] != int(meta.get("dim", -1)):
                raise ValueError(f"vector shape {shape} does not match {len(names)} x {meta.get('dim')}")
            if os.path.getsize(vectors_path) < offset + shape[0] * shape[1] * np.dtype(DTYPE).itemsize:
                raise ValueError("vector file is truncated")
        except Exception as e:
            logger.warning(f"Ignoring invalid art index {meta_path}: {e}")
            return None
        return cls(directory, meta, vectors_path, offset)

    def scores(self, query: np.ndarray) -> np.ndarray:
        """Cosine similarity of the unit vector ``query`` with every indexed vector."""
        n, dim = len(self.filenames), self.dim
        out = np.empty(n, dtype=DTYPE)
        if n == 0:
            return out
        row_bytes = dim * np.dtype(DTYPE).itemsize
        block = max(1, SEARCH_BLOCK_BYTES // row_bytes)
        # One open file for the whole search: a rebuild that replaces it cannot tear a search.
        with open(self.vectors_path, "rb") as f:
            if os.fstat(f.fileno()).st_size < self._offset + n * row_bytes:
                raise ValueError(f"{self.vectors_path} is shorter than its {n} x {dim} vectors")
            for start in range(0, n, block):
                rows = min(block, n - start)
                chunk = np.memmap(f, dtype=DTYPE, mode="r", offset=self._offset + start * row_bytes,
                                  shape=(rows, dim))
                np.matmul(chunk, query, out=out[start:start + rows])
                del chunk  # the last reference: unmaps the block now, keeping resident memory flat
        return out

    def search(self, query_vec: Any, k: int = 5) -> List[Tuple[float, str]]:
        """The ``k`` best ``(score, filename)`` pairs for ``query_vec``, best first."""
        q = unit_vector(query_vec)
        if q is None or not self.filenames or q.shape[0] != self.dim:
            return []
        scores = self.scores(q)
        return [(float(scores[i]), self.filenames[int(i)]) for i in top_k(scores, k)]

    def mtimes(self) -> dict:
        """``{filename: mtime_ns or None}`` as recorded at build time (for incremental updates)."""
        return dict(zip(self.filenames, self._mtimes))

    def vector(self, filename: str) -> Optional[np.ndarray]:
        """A copy of one stored unit vector (for tests and incremental rebuilds)."""
        try:
            i = self.filenames.index(filename)
        except ValueError:
            return None
        row_bytes = self.dim * np.dtype(DTYPE).itemsize
        with open(self.vectors_path, "rb") as f:
            f.seek(self._offset + i * row_bytes)
            return np.frombuffer(f.read(row_bytes), dtype=DTYPE).copy()


class ArtIndexWriter:
    """Streams unit vectors to disk; :meth:`commit` publishes them as the new index."""

    def __init__(self, directory: str, model: str = ""):
        os.makedirs(directory, exist_ok=True)
        self.directory = directory
        self.model = model
        self.dim: Optional[int] = None
        self.filenames: List[str] = []
        self.mtimes: List[Optional[int]] = []
        self._seen = set()
        fd, self._raw_path = tempfile.mkstemp(prefix=".openyugi-art-index-", suffix=".f32", dir=directory)
        self._raw = os.fdopen(fd, "wb")
        self.skipped = 0

    def add(self, filename: str, raw_vec: Any, mtime_ns: Optional[int] = None) -> bool:
        """Adds one vector; ``False`` (and skipped) when empty, zero, duplicate or of another size."""
        vec = unit_vector(raw_vec)
        if vec is None or filename in self._seen:
            self.skipped += 1
            return False
        if self.dim is None:
            self.dim = int(vec.shape[0])
        elif vec.shape[0] != self.dim:
            logger.warning(f"Art index: {filename} has {vec.shape[0]} dims, expected {self.dim}; skipped")
            self.skipped += 1
            return False
        self._raw.write(vec.tobytes())
        self.filenames.append(filename)
        self.mtimes.append(int(mtime_ns) if mtime_ns is not None else None)
        self._seen.add(filename)
        return True

    def abort(self) -> None:
        if not self._raw.closed:
            self._raw.close()
        if os.path.exists(self._raw_path):
            os.remove(self._raw_path)

    def commit(self) -> Optional[ArtIndex]:
        """Writes the ``.npy`` and then ``art_index.json``; returns the opened index (``None`` if empty)."""
        try:
            self._raw.flush()
            os.fsync(self._raw.fileno())
            self._raw.close()
            if not self.filenames:
                return None
            count, dim = len(self.filenames), int(self.dim)
            vec_name = f"art_index-{uuid.uuid4().hex[:12]}.npy"
            vec_path = os.path.join(self.directory, vec_name)
            tmp_vec = vec_path + ".tmp"
            header = {"descr": np.lib.format.dtype_to_descr(np.dtype(DTYPE)), "fortran_order": False,
                      "shape": (count, dim)}
            try:
                with open(tmp_vec, "wb") as out, open(self._raw_path, "rb") as raw:
                    np.lib.format.write_array_header_1_0(out, header)
                    while True:
                        buf = raw.read(SEARCH_BLOCK_BYTES)
                        if not buf:
                            break
                        out.write(buf)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(tmp_vec, vec_path)
            except BaseException:
                if os.path.exists(tmp_vec):
                    os.remove(tmp_vec)
                raise
            meta_path = os.path.join(self.directory, META_NAME)
            previous = None
            try:
                with open(meta_path, encoding="utf-8") as f:
                    previous = os.path.basename(str(json.load(f).get("vectors", ""))) or None
            except (OSError, ValueError):
                pass
            _atomic_write_json(meta_path, {
                "schema_version": SCHEMA_VERSION,
                "model": self.model,
                "dim": dim,
                "count": count,
                "vectors": vec_name,
                "filenames": self.filenames,
                "mtimes": self.mtimes,
            })
            if previous and previous != vec_name:
                try:  # an open search keeps reading its own (now unlinked) file
                    os.remove(os.path.join(self.directory, previous))
                except OSError:
                    pass
            return ArtIndex.open(self.directory)
        finally:
            self.abort()


def write_index(directory: str, items: Iterable[Tuple[str, Any]], model: str = "") -> Optional[ArtIndex]:
    """Writes ``(filename, vector)`` pairs as the index in ``directory``."""
    writer = ArtIndexWriter(directory, model=model)
    try:
        for name, vec in items:
            writer.add(name, vec)
    except BaseException:
        writer.abort()
        raise
    return writer.commit()

