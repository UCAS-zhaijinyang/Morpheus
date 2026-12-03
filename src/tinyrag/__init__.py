"""Load only tiny-rag retrieval modules, avoiding its import-time parsers and LLMs."""
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "third_party" / "tiny-rag" / "tinyrag"
if not SOURCE.is_dir():
    raise ImportError("Initialize tiny-rag with git submodule update --init")
