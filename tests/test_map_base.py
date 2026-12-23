"""map.html 從哪裡讀機能資料：
- BASE 那一行要保持 data/site/poi/（file://、GitHub Pages 用；update.yml 也靠這一行）
- Cloudflare 的 map 站要能從自己的網址推出 eco-data 站（siteBase）"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAP = (ROOT / "map.html").read_text(encoding="utf-8")
FLOW = (ROOT / ".github" / "workflows" / "update.yml").read_text(encoding="utf-8")
LINE = "const BASE = 'data/site/poi/';"
NODE = shutil.which("node")


class MapBase(unittest.TestCase):
    def test_base_line(self):
        self.assertEqual(MAP.count(LINE), 1)
        self.assertIn(LINE, FLOW)
        self.assertIsNone(re.search(r"https://[\w.-]+\.workers\.dev", MAP))   # 網址不寫在檔案裡

    @unittest.skipUnless(NODE, "沒有 node")
    def test_site_base(self):
        core = MAP[MAP.index("function siteBase"):MAP.index("/* </eco-site> */")]
        cases = [["map.abc.workers.dev", "data/site/poi/"], ["", "data/site/poi/"], ["x.github.io", "data/site/poi/"],
                 ["map.abc.workers.dev", "https://e.example/poi/"], ["map.abc.workers.dev.evil.com", "data/site/poi/"], ["map.a.b.workers.dev", "data/site/poi/"]]
        js = core + ";process.stdout.write(JSON.stringify(%s.map(c=>siteBase(c[0],c[1]))))" % json.dumps(cases)
        out = subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), ["https://eco-data.abc.workers.dev/poi/", "data/site/poi/", "data/site/poi/",
                                                  "https://e.example/poi/", "data/site/poi/", "data/site/poi/"])


if __name__ == "__main__":
    unittest.main()
