"""把本機 data/site/poi/ 已抓好的格子補上 GitHub（每格留抓取時間較新的那份）。
用法：python tools/push_poi.py          合併後推上 main（要登入 GitHub 時會跳視窗）
      python tools/push_poi.py --dry    只合併、列出差異，不推
在系統暫存資料夾抓最新版來做，不改本機資料；不強制推送。只有公開地圖資料。"""
import json
import os
import stat
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import poi  # noqa: E402

REPO = "https://github.com/DennyTLYang666/economic.git"


def git(d, *a):
    subprocess.run(["git", "-C", str(d), *a], check=True)


def merge(repo):
    cfg = poi.load_cfg(json.loads((repo / "config" / "poi.json").read_text(encoding="utf-8")))
    site = repo / "data" / "site"
    d, ld = poi.out_dir(site), poi.out_dir(ROOT / "data" / "site")
    remote, local = poi.read_index(d), poi.read_index(ld)
    if not remote or not local:
        raise SystemExit("讀不到 index.json，沒有合併")
    tiles, before, took = dict(remote["tiles"]), remote["summary"], 0
    for k, t in local["tiles"].items():
        a, b = poi._parse_at(t.get("at")), poi._parse_at((tiles.get(k) or {}).get("at"))
        if not a or (b and a <= b):
            continue
        rows = poi._read_rows(ld, k) if t.get("n") else []
        if t.get("n") and not rows:
            continue   # 本機檔案缺或壞：不拿空的蓋過去
        poi.write_tile(d, k, rows)
        tiles[k] = dict(t)
        took += 1
    if not took:
        return 0
    now = datetime.now(timezone(timedelta(hours=8)))
    poi.write_index(d, cfg, tiles, now)
    poi.apply_extras(cfg, site, now)
    after = poi.read_index(d)["summary"]
    print("補上 %d 格；已抓 %s → %s 格，地點 %s → %s 筆" % (took, before["done"], after["done"], before["pois"], after["pois"]))
    if after["done"] < before["done"] or after["pois"] < before["pois"] * 0.9:
        raise SystemExit("合併後反而變少，停止，沒有推送")
    return took


def main():
    tmp = Path(tempfile.mkdtemp(prefix="eco-push-"))
    try:
        repo = tmp / "repo"
        subprocess.run(["git", "clone", "-q", "--depth", "1", "-c", "core.autocrlf=false", REPO, str(repo)], check=True)
        if not merge(repo):
            print("GitHub 上已經是最新，不用推")
            return
        git(repo, "add", "-A", "data/site/poi")
        git(repo, "commit", "-q", "-m", "data: 補上本機已抓的地圖機能格子")
        if "--dry" in sys.argv:
            print("試跑：沒有推送")
            return
        git(repo, "push", "origin", "HEAD:main")
        print("已推上 GitHub；下一次「更新市場資料」跑完，網站就會更新")
    finally:
        shutil.rmtree(tmp, onerror=lambda f, p, e: (os.chmod(p, stat.S_IWRITE), f(p)))


if __name__ == "__main__":
    main()
