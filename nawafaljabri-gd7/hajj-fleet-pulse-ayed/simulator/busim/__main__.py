"""Entry point: `python -m busim` (or the `busim` script)."""
from __future__ import annotations

import sys

import uvicorn

from .config import ConfigError, load_config
from .server import create_app


def main() -> None:
    try:
        cfg, sources = load_config()
    except ConfigError as e:
        print(f"busim: invalid configuration: {e}", file=sys.stderr)
        sys.exit(2)
    app = create_app(cfg, sources)
    uvicorn.run(app, host=cfg.server.host, port=cfg.server.port, log_level="info", ws_ping_interval=20)


if __name__ == "__main__":
    main()
