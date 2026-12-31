"""Keep the DSH upload API compatible with older plugins."""
from tmuxweb.chunk_uploads import CHUNK, MAX_FILE, Upload, Uploads

__all__ = ["CHUNK", "MAX_FILE", "Upload", "Uploads"]
