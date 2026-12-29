# Memory and Low Memory mode

OpenYuGi keeps the card catalogs, the price book and a few indexes in memory, so that pages answer at once. The
automatic updates need much more memory for a short time. Some of them (prices, values) run in a child process of
their own, which gives all of its memory back when it exits (see [Updates.md](Updates.md) for where that is so). The
others run in the server. On a small server, such as a container with 4 GB and no swap, this page is about what
keeps that work within bounds.

## Low Memory mode

**Settings → Performance** shows the memory limit and the CPUs found, the update running right now and the server
process's memory (not on macOS and Windows, which have no `/proc`). Choose:

| Setting | Behaviour |
| --- | --- |
| **Auto** (default) | On when the container or machine has **6 GB or less** |
| **On** | Always on |
| **Off** | Always off |

The limits are the smallest ones of the cgroup the server runs in and of those above it (`memory.max`, `cpu.max`;
cgroup v1 too): that of a container, or of a systemd service with `MemoryMax`. They are never more than the machine
has, or what `/proc/meminfo` says (an LXC container shows its limit there). Where the system does not say (Windows), no memory limit is found and Auto stays off.

The automatic updates run one at a time, in every mode. In Low Memory mode an update first waits up to two minutes
while memory is short, and says so ("Waiting for free memory"). The signal is the cgroup's pressure information (v2):
work waited for memory in at least 10 % of the last 10 s. Browsing and editing never wait.

Each update takes a turn on one shared slot (`src/services/memory_budget.py`, `heavy`). Nothing else uses it yet. Other
expensive work that does will run one at a time with the updates in Low Memory mode, else up to half the CPUs, at most
three.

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
