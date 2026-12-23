"""
-----------------------
- test_raw_options.py -
-----------------------

The `Raw` marker on downloader options fields that are passed to the tool raw and can name a
program, a file or a folder (32.7): yt-dlp's params, gallery-dl's config and the browser's
profile_dir. Plain options stay unmarked.
"""

# Local Imports
from udl.plugins.downloaders.base import raw_option_fields
from udl.plugins.downloaders.browser import BrowserOptions
from udl.plugins.downloaders.gallerydl import GalleryDlOptions
from udl.plugins.downloaders.http import HttpOptions
from udl.plugins.downloaders.scraper import ScraperOptions
from udl.plugins.downloaders.ytdlp import YtDlpOptions


def test_the_built_in_downloaders_mark_their_raw_option_fields() -> None:
    assert raw_option_fields(YtDlpOptions) == {"params"}
    assert raw_option_fields(GalleryDlOptions) == {"config"}
    assert raw_option_fields(BrowserOptions) == {"profile_dir"}
    assert raw_option_fields(HttpOptions) == set()
    assert raw_option_fields(ScraperOptions) == set()
