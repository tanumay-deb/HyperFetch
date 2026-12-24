"""A file name the browser chose is kept as it is (B36).

filename_from_url ran the browser's name through sanitize(), which is for
names taken from a link: it %-decodes and cuts at "?" or "#". The capture
sends the browser's own name for the file, from Content-Disposition: "C# in
Depth.pdf" was saved as Other\\C.bin. A name the extension took from the
link itself (the grab panel's, the video button's) is still read as one."""
import utils


def test_the_browsers_own_name_keeps_its_hash_and_type():
    assert utils.filename_from_url("https://x.test/get?id=5", "C# in Depth.pdf") == "C# in Depth.pdf"
    assert utils.filename_from_url("https://x.test/dl", "Invoice #123.pdf") == "Invoice #123.pdf"
    assert utils.filename_from_url("https://x.test/a%25b", "100% sure.pdf") == "100% sure.pdf"
    assert utils.filename_from_url("https://x.test/x", "a:b?.zip") == "a_b_.zip"   # Windows' rules


def test_a_name_taken_from_the_link_is_read_as_the_links():
    assert utils.filename_from_url("https://x.test/my%20file.zip", "my%20file.zip") == "my file.zip"
    assert utils.filename_from_url("https://x.test/v.mp4#t=10", "v.mp4#t=10") == "v.mp4"
    assert utils.filename_from_url("https://x.test/f.iso?sig=1", "f.iso") == "f.iso"


def test_no_name_is_still_the_links():
    assert utils.filename_from_url("https://x.test/files/a%20b.zip?x=1") == "a b.zip"
    assert utils.filename_from_url("https://x.test/", "") == "download.bin"
