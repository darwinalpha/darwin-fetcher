import sys, time
from pathlib import Path
mode, tag, out_dir = sys.argv[1], sys.argv[2], sys.argv[3]
Path(out_dir, tag + '.' + mode).write_text(
    f'{time.monotonic():.6f}\n', encoding='utf-8'
)
