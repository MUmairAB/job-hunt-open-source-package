"""Run the owner-extraction evaluation for one local student and sample its memory.

The evaluation itself is the existing runner. A sampler reads the resident memory
of the local Ollama processes every half second and records the peaks privately.
"""

import argparse
import json
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

from jobcopilot.config import load_settings
from jobcopilot.evaluation import owner_extraction

# The project daemon may be started by a relative or absolute path to this directory.
PROJECT_TOOLS = "data/tools/ollama-v0.40.16/"


def ollama_memory() -> tuple[int, int]:
    """Return resident bytes of the project's model server and of all project daemon processes.

    Only executables under the project's tool directory count, so another local
    Ollama installation does not inflate the measurement.
    """
    listing = subprocess.run(
        ["ps", "-axo", "rss=,command="], capture_output=True, text=True, check=True
    ).stdout
    model = total = 0
    for line in listing.splitlines():
        size, _, command = line.strip().partition(" ")
        executable = command.partition(" --")[0]
        if PROJECT_TOOLS not in executable or not size.isdigit():
            continue
        total += int(size) * 1024
        if executable.endswith("llama-server"):
            model += int(size) * 1024
    return model, total


def installed_digest(config: Path) -> str | None:
    """Return the configured model's digest from the local model inventory.

    The extraction report omits its digest when an item fails before any
    generation is verified, so the run records the inventory digest as well.
    """
    models = load_settings(config).models
    with urllib.request.urlopen(f"{models.endpoint}/api/tags", timeout=10) as response:
        inventory = json.load(response)["models"]
    digests = [item["digest"] for item in inventory if item.get("name") == models.model]
    return digests[0] if len(digests) == 1 else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--split", choices=("development", "test"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    digest_before = installed_digest(arguments.config)
    peaks = {"model_server_rss_bytes": 0, "project_ollama_rss_bytes": 0, "samples": 0}
    stop = threading.Event()

    def sample() -> None:
        while not stop.is_set():
            model, total = ollama_memory()
            peaks["model_server_rss_bytes"] = max(peaks["model_server_rss_bytes"], model)
            peaks["project_ollama_rss_bytes"] = max(peaks["project_ollama_rss_bytes"], total)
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
        "model_digest_before": digest_before,
        "model_digest_after": installed_digest(arguments.config),
        "interval_seconds": 0.5,
        "scope": "Sampled resident set size of the project's Ollama processes; unified "
        "memory used by Metal buffers may not appear in it",
        "wall_seconds": time.time() - started,
    }
    arguments.output.with_suffix(".memory.json").write_text(json.dumps(memory, indent=2) + "\n")
    print(json.dumps(memory, indent=2))


if __name__ == "__main__":
    main()
