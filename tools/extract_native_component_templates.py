"""Compatibility entry point for the packaged local template extractor."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp_server"))
from multisim_mcp.template_extraction import (
    _write_template, extract_probe_templates, extract_structural_templates,
    extract_templates, main,
)

if __name__ == "__main__":
    main()
