from pathlib import Path

_CURRENT_DIR = Path(__file__).resolve().parent
_CT_DIR = _CURRENT_DIR / "ct"

ALMALINUX_SAMPLE = _CT_DIR / "almalinux.hcl"
MINIMAL_CT = (_CT_DIR / "minimal.hcl").read_text()
SAMPLE_CT = (_CT_DIR / "sample.hcl").read_text()
# A config that uses every option of the schema.
FULL_CT = (_CT_DIR / "snippet.hcl").read_text()
