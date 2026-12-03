from apps.plugins.loader import PluginManager


def test_plugin_page_keeps_declared_views_and_columns():
    page = PluginManager._normalize_plugin_page({
        "page": {
            "title": " Viewer Log ",
            "views": [
                {
                    "id": "recent",
                    "label": "Recent",
                    "action": "recent",
                    "columns": [
                        {"key": "username", "label": "User"},
                        {"key": "", "label": "Dropped"},
                        "not-a-column",
                    ],
                },
                {"id": "", "label": "Nope", "action": "recent"},
            ],
        }
    })

    assert page == {
        "title": "Viewer Log",
        "layout": "table",
        "views": [
            {
                "id": "recent",
                "label": "Recent",
                "action": "recent",
                "columns": [{"key": "username", "label": "User"}],
            }
        ],
    }


def test_settings_page_can_be_help_only():
    page = PluginManager._normalize_plugin_page({
        "page": {
            "title": "Olympus Guide",
            "layout": "settings",
            "help": [
                {"title": " Start ", "body": "Press Apply after Save."},
                {"title": "", "body": "dropped"},
            ],
        }
    })
    assert page["layout"] == "settings"
    assert page["help"] == [{"title": "Start", "body": "Press Apply after Save."}]


def test_plugin_without_a_page_stays_a_normal_plugin():
    assert PluginManager._normalize_plugin_page({"name": "Example"}) is None
    assert PluginManager._normalize_plugin_page({"page": {"title": "Empty", "views": []}}) is None
