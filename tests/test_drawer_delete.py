"""The drawer's Delete asks about its own download, shown in the list or not
(B30). It went through the list's selection, which keeps only downloads with
a card: for one filtered out of view - the drawer stays on it, pinned or not -
the selection came out empty and the click did nothing."""
import types

import task as T
from gui2.app_actions import ActionsMixin


def test_the_drawers_delete_asks_about_its_download_when_it_has_no_card():
    t = T.DownloadTask("https://x.test/a.zip", "C:/D/a.zip", filename="a.zip")
    asked = []
    w = types.SimpleNamespace(
        queue=types.SimpleNamespace(get_task=lambda i: t if i == t.id else None),
        list=types.SimpleNamespace(set_selection=lambda ids: None,     # no card: nothing kept
                                   selected_ids=lambda: set()),
        drawer=types.SimpleNamespace(close_drawer=lambda: None),
        _delete_tasks=lambda ts: asked.append([x.filename for x in ts]),
        _sel_tasks=lambda: [])
    w._del_selected = lambda: w._delete_tasks(w._sel_tasks())
    ActionsMixin._on_card_action(w, "delete", t.id)
    assert asked == [["a.zip"]]
