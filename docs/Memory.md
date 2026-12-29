# Memory and Low Memory mode

OpenYuGi keeps the card catalogs, the price book and a few indexes in memory, so that pages answer at once. The
automatic updates need much more memory for a short time. Most of them run in a child process of their own
(`src/services/job_child.py`), which gives all of its memory back when it exits. The others change what the server has
loaded and run in the server. On a small server, such as a container with 4 GB and no swap, this page is about what
keeps that work within bounds.

## Low Memory mode

**Settings → Performance** shows the memory limit and the CPUs found, the expensive jobs running right now and the
server process's memory. Choose:

| Setting | Behaviour |
| --- | --- |
| **Auto** (default) | On when the container or machine has **6 GB or less** |
| **On** | Always on |
| **Off** | Always off |

The limits come from the container's cgroup (`memory.max`, `cpu.max`; cgroup v1 too), not from the host. If there is
no cgroup, the machine's memory and CPUs count. Where the system does not say (Windows), no limit is found and Auto
stays off.

Expensive work takes a turn on one shared slot (`src/services/memory_budget.py`, `heavy`). The automatic updates use
it. Normal work, such as browsing and editing the collection, never waits for it.

| Mode | Expensive jobs at a time |
| --- | --- |
| On | 1 |
| Off | half the CPUs, at least 1, at most 3 |

In Low Memory mode, an expensive job that got its turn first waits up to two minutes while the container is short of
memory. The signal is the cgroup's pressure information: work waited for memory in at least 10 % of the last 10 s.

The setting is `low_memory_mode` in `config.json` (`auto`, `on`, `off`). It is recorded in the history. Programs read
and change it with `GET`/`PATCH /api/v1/settings/memory`; changing it needs the scope `admin`.

## After expensive work

When an expensive job ends, the collector runs. The memory Python freed then goes back to the system (`malloc_trim`,
where glibc has it). Without that, glibc keeps freed memory in its heaps, and a server that once needed 2 GB keeps
looking like it needs 2 GB. At the start, and in the update jobs' child processes, glibc gets at most two arenas: each
thread of the I/O pool may otherwise keep a heap of its own. If `MALLOC_ARENA_MAX` is set, it is respected. On macOS
and Windows neither applies, and nothing changes.

## Measuring memory

Measure the container, not one process: `memory.current` and `memory.peak` of the cgroup, or `memory.stat` (`anon` is
what the processes hold; `file` is the page cache, which the kernel gives back by itself). The resident memory of the
server process alone misses the child processes of the jobs.
