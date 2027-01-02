# Measuring the alien channel

Throwaway tools behind the figures in [the plan's Status](../alien-speak-plan.md#status).
No test runs them. Take figures only on a quiet machine (load below about 3): under
load they are 2 to 1000 times worse, and spinning suffers most.

| What | How |
| --- | --- |
| The ring, through the sequencer | `alien bench` |
| One sleeping wake-up, the floor | `gcc -O2 -pthread floor.c -o floor && ./floor 2 4` |
| Tool server, compiled client | `python3 -I -B docs/alien-measure/tool.py` |
| Gear 2 beside a bare UDP echo | `sh docs/alien-measure/gear2.sh` |
| A line on real tailcat | `python3 -I -B docs/alien-measure/tailcat_wire.py` (never run yet) |
| Whether `AF_XDP` works in a container | `gcc -O2 -static xdp_probe.c`, then run it there with `--cap-add NET_ADMIN --cap-add BPF` |

These are copies of scripts that ran from a temporary folder, changed to find the
program inside this repository. They were syntax-checked after that change, not rerun.
