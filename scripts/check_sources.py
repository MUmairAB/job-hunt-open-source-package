"""Run an explicitly enabled read-only ATS integration check."""

import argparse
import json
from datetime import UTC, datetime
from typing import cast

from jobcopilot.sources.fetch import fetch_board
from jobcopilot.sources.models import SourceName
from jobcopilot.sources.transport import SourceTransport


def main() -> None:
    """Print aggregate results without saving or displaying posting content."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Enable real read-only source requests")
    parser.add_argument("--source", choices=("greenhouse", "lever", "ashby"), required=True)
    parser.add_argument("--board", required=True)
    parser.add_argument("--company", required=True)
    arguments = parser.parse_args()
    if not arguments.live:
        parser.error("Live requests require --live; ordinary tests stay offline")
    transport = SourceTransport()
    try:
        postings = fetch_board(
            cast(SourceName, arguments.source), arguments.board, arguments.company, transport
        )
        for posting in postings:
            _ = posting.content_hash
    except ValueError:
        parser.exit(1, "Source check failed; inspect access, board configuration and limits.\n")
    print(
        json.dumps(
            {
                "checked_at": datetime.now(UTC).isoformat(),
                "source": arguments.source,
                "board": arguments.board,
                "postings": len(postings),
                "requests": transport.requests_used,
                "read_integration_status": "PASS",
                "model_quality_status": "NOT_RUN",
                "market_eligibility_status": "NOT_EVALUATED",
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
