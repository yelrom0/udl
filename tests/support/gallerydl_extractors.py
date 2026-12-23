"""
--------------------------
- gallerydl_extractors.py -
--------------------------

gallery-dl with the tests' own extractor (tests/fixtures/gallery-dl/udltest.py), in either mode
"""

# System Imports
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

# Local Imports
from udl.plugins.downloaders.gallerydl import GalleryDlMode, GalleryDlOptions

EXTRACTORS: Final[Path] = Path(__file__).parent.parent / "fixtures" / "gallery-dl"


@contextmanager
def udltest_options(mode: GalleryDlMode) -> Generator[GalleryDlOptions]:
    """Options for a gallery-dl that has the udltest extractor.

    Both modes load it from `extractor.module-sources` (in a worker, its Python API needs udl to
    load those sources too; the command line reads the setting itself).
    """
    yield GalleryDlOptions(mode=mode, config={"extractor": {"module-sources": [str(EXTRACTORS)]}})
