"""Read AAVSO stage timings from stdin, or from the operator host with --live."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import shlex
import statistics
import subprocess
import sys


def live_entries(days):
    config = Path(__file__).resolve().parents[1] / "runtime/native-release-operator.json"
    operator = json.loads(config.read_text())
    command = shlex.join(["journalctl", "-q", "--no-pager", "-o", "cat",
                          "-u", "exoplanet-world-submission", "--since", f"{days} days ago",
                          "--grep", "AAVSO_TIMING "])
    result = subprocess.run(["ssh", "-i", operator["identity"], "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                             operator["host"], command], text=True, capture_output=True, timeout=45)
    # journalctl also returns 1 for no matches. Do not mask permission errors.
    if result.returncode == 1 and not result.stdout and not result.stderr:
        return []
    result.check_returncode()
    return result.stdout.splitlines()


def report(lines):
    groups = defaultdict(lambda: defaultdict(list))
    for line in lines:
        _, marker, payload = line.partition("AAVSO_TIMING ")
        if not marker:
            continue
        data = json.loads(payload)
        rows = groups[(data["flow"], data["outcome"])]
        rows["total"].append(data["total_ms"])
        for key, duration in data["stages_ms"].items():
            rows[key].append(duration)
    if not groups:
        print("No AAVSO timings found in the selected window.")
    for (flow, outcome), rows in sorted(groups.items()):
        print(f"\n{flow} / {outcome}")
        print(f"{'Stage':20} {'Runs':>6} {'>5s':>6} {'Median (s)':>12} {'p90 (s)':>10}")
        for key, values in sorted(rows.items(), key=lambda item: (item[0] != "total", -sum(item[1]))):
            median = statistics.median(values) / 1000
            p90 = statistics.quantiles(values, n=10, method="inclusive")[8] / 1000 if len(values) >= 10 else None
            tail = f"{p90:.2f}" if p90 is not None else "—"
            print(f"{key:20} {len(values):6} {sum(x > 5000 for x in values):6} {median:12.2f} {tail:>10}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Read only timing events from the private service journal.")
    parser.add_argument("--days", type=int, default=7)
    options = parser.parse_args()
    if not 1 <= options.days <= 90:
        parser.error("--days must be between 1 and 90")
    report(live_entries(options.days) if options.live else sys.stdin)
