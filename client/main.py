"""Client entry point: python -m client.main [config.yaml]"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

from .archive import archive_settings, run_archive_loop
from .config import load_client_config, resolve_config_path
from .sync import run_polling_loop


def main(argv: list[str] | None = None) -> None:
    argv = argv if argv is not None else sys.argv[1:]
    config_path = resolve_config_path(argv[0] if argv else None)

    config = load_client_config(config_path)
    (config.vault_dir / ".sync").mkdir(parents=True, exist_ok=True)

    # Archive-step mount point (vault-archive-flywheel card ②): independent
    # interval_minutes cadence on a daemon thread, fully try/isolated inside
    # run_archive_loop — an archive failure can never touch the sync lane
    # (client/sync.py is untouched by design). No `archive:` section or
    # enabled=false → thread never starts (pure-replica machines: zero actions).
    archive_cfg = archive_settings(config)
    if archive_cfg is not None:
        threading.Thread(
            target=run_archive_loop,
            args=(archive_cfg,),
            name="client-archive",
            daemon=True,
        ).start()

    try:
        run_polling_loop(config)
    except KeyboardInterrupt:
        print("Stopped")


if __name__ == "__main__":
    main()
