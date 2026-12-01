"""Run the owner-extraction evaluation for one local student and sample its memory.

The evaluation itself is the existing runner. A sampler reads the resident memory
of the local Ollama processes every half second and records the peaks privately.
"""

import argparse
import json
import subprocess
import threading
import time
from pathlib import Path

from jobcopilot.evaluation import owner_extraction


def ollama_memory() -> tuple[int, int]:
    """Return resident bytes of model runner processes and of all Ollama processes."""
    listing = subprocess.run(
        ["ps", "-axo", "rss=,command="], capture_output=True, text=True, check=True
    ).stdout
    runner = total = 0
    for line in listing.splitlines():
        size, _, command = line.strip().partition(" ")
        if "ollama" not in command or not size.isdigit():
            continue
        total += int(size) * 1024
        if " runner" in command:
            runner += int(size) * 1024
    return runner, total


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--split", choices=("development", "test"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    peaks = {"runner_rss_bytes": 0, "ollama_rss_bytes": 0, "samples": 0}
    stop = threading.Event()

    def sample() -> None:
        while not stop.is_set():
            runner, total = ollama_memory()
            peaks["runner_rss_bytes"] = max(peaks["runner_rss_bytes"], runner)
            peaks["ollama_rss_bytes"] = max(peaks["ollama_rss_bytes"], total)
            peaks["samples"] += 1
            stop.wait(0.5)

    sampler = threading.Thread(target=sample, daemon=True)
    started = time.time()
    sampler.start()
    try:
        owner_extraction.main(
            [
                "--live",
                "--config",
                str(arguments.config),
                "--packet",
                str(arguments.packet),
                "--split",
                arguments.split,
                "--output",
                str(arguments.output),
                "--timeout-seconds",
                "180",
            ]
        )
    finally:
        stop.set()
        sampler.join()
    memory = peaks | {
        "interval_seconds": 0.5,
        "scope": "Resident set size of local Ollama processes, sampled; not a GPU memory bound",
        "wall_seconds": time.time() - started,
    }
    arguments.output.with_suffix(".memory.json").write_text(json.dumps(memory, indent=2) + "\n")
    print(json.dumps(memory, indent=2))


if __name__ == "__main__":
    main()
