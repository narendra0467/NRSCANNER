"""``python -m nrscanner ...`` is the same as ``nrscan ...`` (the desktop shortcut starts the scanner this way)."""

from nrscanner.cli import main

raise SystemExit(main())
