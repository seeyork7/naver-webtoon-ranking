import csv
import glob
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
import requests

# ================= 설정 =================
ORDER_TYPE = "view"        # 'view'(조회순), 'user'(인기순), 'star'(별점순)
TOP_N_PER_DAY = 10         # 요일별 상위 N개만 수집 (전체 수집 시 None 입력)
REQUEST_DELAY = 0.4        # 요청 간 대기 시간(초) - 차단 방지용
# ========================================

KST = timezone(timedelta(hours=9))
os.makedirs("data/daily", exist_ok=True)

WEEKDAY_KEYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
DAY_MAP = {
    "MONDAY": "월", "TUESDAY": "화", "WEDNESDAY": "수",
    "THURSDAY": "목", "FRIDAY": "금", "SATURDAY": "토", "SUNDAY": "일",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": "https://comic.naver.com/webtoon",
}

FIELDNAMES = [
    "titleId", "title", "day", "dayRank", "prevTotalRank",
    "likes", "ratingCount", "comments", "interestDelta",
    "favoriteCount", "latestNo",
]


def load_previous_favorites() -> dict:
    """가장 최근 발행된 주간 CSV에서 titleId별 관심웹툰 수를 불러옵니다."""
    existing_csvs = sorted(glob.glob("data/webtoon_metrics_*.csv"))
    if not existing_csvs:
        return {}

    prev_map = {}
    with open(existing_csvs[-1], mode="r", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            try:
                prev_map[str(row["titleId"])] = int(row.get("favoriteCount", 0))
            except (ValueError, KeyError):
                continue
    return prev_map


def get_title_info(session: requests.Session, title_id: int) -> int:
    url = f"https://comic.naver.com/api/article/list/info?titleId={title_id}"
    try:
        res = session.get(url, timeout=10)
        res.raise_for_status()
        return int(res.json().get("favoriteCount", 0))
    except Exception:
        return 0


def get_latest_episode(session: requests.Session, title_id: int) -> tuple[int, int]:
    url = f"https://comic.naver.com/api/article/list?titleId={title_id}&page=1"
    try:
        res = session.get(url, timeout=10)
        res.raise_for_status()
        articles = res.json().get("articleList", [])
        if not articles:
            return 0, 0
        latest = articles[0]
        return int(latest.get("no", 0)), int(latest.get("starScoreCount", 0))
    except Exception:
        return 0, 0


def get_episode_likes(session: requests.Session, title_id: int, no: int) -> int:
    if not no:
        return 0
    url = "https://common.like.naver.com/v1/search/contents"
    try:
        res = session.get(url, params={"q": f"COMIC[{title_id}_{no}]"}, timeout=10)
        res.raise_for_status()
        contents = res.json().get("contents", [])
        if contents and contents[0].get("reactions"):
            for r in contents[0]["reactions"]:
                if r.get("reactionType") == "like":
                    return int(r.get("count", 0))
        return 0
    except Exception:
        return 0


def get_episode_comments(session: requests.Session, title_id: int, no: int) -> int:
    if not no:
        return 0
    url = "https://apis.naver.com/commentBox/cbox/web_naver_list_jsonp.json"
    params = {
        "ticket": "comic", "pool": "cbox3", "lang": "ko", "country": "KR",
        "objectId": f"{title_id}_{no}", "pageSize": 1, "page": 1,
    }
    headers = {**HEADERS, "Referer": f"https://comic.naver.com/webtoon/detail?titleId={title_id}&no={no}"}
    try:
        res = session.get(url, params=params, headers=headers, timeout=10)
        res.raise_for_status()
        text = res.text.strip()
        json_str = text[text.find("(") + 1 : text.rfind(")")]
        data = json.loads(json_str)
        return int(data.get("result", {}).get("count", {}).get("total", 0))
    except Exception:
        return 0


def collect_daily():
    """자정(00:00 KST) 실행 시 방금 지나간 요일(1시간 전 기준)의 웹툰만 수집"""
    now_kst = datetime.now(KST)
    target_eng_day = WEEKDAY_KEYS[(now_kst - timedelta(hours=1)).weekday()]
    kor_day = DAY_MAP[target_eng_day]

    session = requests.Session()
    session.headers.update(HEADERS)
    prev_favs = load_previous_favorites()

    res = session.get(
        "https://comic.naver.com/api/webtoon/titlelist/weekday",
        params={"order": ORDER_TYPE},
        timeout=15,
    )
    res.raise_for_status()
    webtoons = res.json().get("titleListMap", {}).get(target_eng_day, [])
    if TOP_N_PER_DAY:
        webtoons = webtoons[:TOP_N_PER_DAY]

    print(f"[{now_kst.strftime('%Y-%m-%d %H:%M KST')}] {kor_day}요웹툰({target_eng_day}) {len(webtoons)}개 수집 시작...")

    rows = []
    for rank, item in enumerate(webtoons, start=1):
        title_id = item.get("titleId")
        title_name = item.get("titleName", "").strip()

        fav_count = get_title_info(session, title_id)
        latest_no, rating_count = get_latest_episode(session, title_id)
        likes = get_episode_likes(session, title_id, latest_no)
        comments = get_episode_comments(session, title_id, latest_no)
        time.sleep(REQUEST_DELAY)

        prev_fav = prev_favs.get(str(title_id))
        interest_delta = (fav_count - prev_fav) if prev_fav is not None else 0

        rows.append({
            "titleId": title_id,
            "title": title_name,
            "day": kor_day,
            "dayRank": rank,
            "prevTotalRank": "",
            "likes": likes,
            "ratingCount": rating_count,
            "comments": comments,
            "interestDelta": interest_delta,
            "favoriteCount": fav_count,
            "latestNo": latest_no,
        })
        print(f"  - {rank}위 {title_name}: 좋아요 {likes:,} | 댓글 {comments:,} | 관심 {fav_count:,}")

    daily_file = f"data/daily/{target_eng_day}.csv"
    with open(daily_file, mode="w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)

    print(f"일일 수집 완료: '{daily_file}' 저장됨.")


def publish_weekly():
    """수요일 발표: 7개 요일 파일이 모두 모이면 주간 CSV 병합 및 index.json 갱신"""
    missing = [d for d in WEEKDAY_KEYS if not os.path.exists(f"data/daily/{d}.csv")]
    if missing:
        print(f"아직 7일 치가 모두 모이지 않아 발표를 건너뜁니다. (미수집 요일: {', '.join(missing)})")
        return

    merged_rows = []
    for eng_day in WEEKDAY_KEYS:
        with open(f"data/daily/{eng_day}.csv", mode="r", encoding="utf-8-sig") as f:
            merged_rows.extend(list(csv.DictReader(f)))

    today_kst = datetime.now(KST).strftime("%Y-%m-%d")
    weekly_file = f"data/webtoon_metrics_{today_kst}.csv"
    with open(weekly_file, mode="w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(merged_rows)

    # index.json 갱신
    files = sorted(glob.glob("data/webtoon_metrics_*.csv"), reverse=True)
    payload = {
        "updatedAt": datetime.now(KST).strftime("%Y-%m-%dT%H:%M:%S+09:00"),
        "files": [
            {
                "date": os.path.basename(f).replace("webtoon_metrics_", "").replace(".csv", ""),
                "path": f.replace("\\", "/"),
            }
            for f in files
        ],
    }
    with open("data/index.json", "w", encoding="utf-8") as out:
        json.dump(payload, out, ensure_ascii=False, indent=2)

    print(f"수요일 주간 발표 완료! '{weekly_file}' ({len(merged_rows)}편) 및 data/index.json 갱신됨.")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "daily"
    if mode == "publish":
        publish_weekly()
    else:
        collect_daily()
