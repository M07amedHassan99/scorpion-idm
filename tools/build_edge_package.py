# -*- coding: utf-8 -*-
"""Build the Edge Add-ons zip: the extension plus English/Arabic store texts.

The locales live only in the store package. The desktop app syncs the unpacked extension from a fixed
file list, so a default_locale in browser-extension/manifest.json would stop that copy from loading.
"""
import json
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "browser-extension")
SHORT = {
    "en_US": "Download manager and video downloader: save files and videos faster with the Scorpion Download Manager app for Windows.",
    "ar": "مدير تنزيلات وبرنامج تحميل فيديو: حمّل الملفات والفيديوهات أسرع مع برنامج سكوربيون على ويندوز.",
}


def build(out_dir):
    with open(os.path.join(SRC, "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    manifest["default_locale"] = "en_US"
    manifest["description"] = "__MSG_extDescription__"
    out = os.path.join(out_dir, f"Scorpion-Browser-Extension-{manifest['version']}.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for loc, text in SHORT.items():
            assert len(text) <= 132, (loc, len(text))
            z.writestr(f"_locales/{loc}/messages.json",
                       json.dumps({"extDescription": {"message": text}}, ensure_ascii=False, indent=2))
        for base, _dirs, files in os.walk(SRC):
            for name in sorted(files):
                rel = os.path.relpath(os.path.join(base, name), SRC).replace(os.sep, "/")
                if rel not in ("manifest.json", "bridge-auth.json"):  # never ship the local pairing token
                    z.write(os.path.join(base, name), rel)
    return out


if __name__ == "__main__":
    print(build(sys.argv[1]))
