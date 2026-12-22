import csv
import glob
import json
import os
import time
from datetime import datetime
import requests

# ================= 설정 =================
ORDER_TYPE = "view"        # 'view'(조회순), 'user'(인기순), 'star'(별점순)
TOP_N_PER_DAY = 10         # 요일별 상위 N개만 수집 (전체 수집 시 None 입력)
REQUEST_DELAY = 0.4        # 요청 간 대기 시간(초) - 차단 방지용
# ========================================

os.makedirs("data", exist_ok=True)
existing_csvs = sorted(glob.glob("data/webtoon_metrics_*.csv"))
PREV_CSV_PATH = existing_csvs[-1] if existing_csvs else ""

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


def load_previous_favorites(csv_path: str) -> dict:
    """지난주 CSV에서 titleId별 관심웹툰 수를 불러옵니다."""
    prev_map = {}
    if not csv_path or not os.path.exists(csv_path):
        return prev_map

    with open(csv_path, mode="r", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            try:
                prev_map[str(row["titleId"])] = int(row.get("favoriteCount", 0))
            except (ValueError, KeyError):
                continue
    return prev_map


def get_title_info(session: requests.Session, title_id: int) -> int:
    """작품의 총 관심웹툰 수(favoriteCount) 조회"""
    url = f"https://comic.naver.com/api/article/list/info?titleId={title_id}"
    try:
        res = session.get(url, timeout=10)
        res.raise_for_status()
        return int(res.json().get("favoriteCount", 0))
    except Exception:
        return 0


def get_latest_episode(session: requests.Session, title_id: int) -> tuple[int, int]:
    """최신 무료 회차 번호(no)와 별점 참여자 수 반환"""
    url = f"https://comic.naver.com/api/article/list?titleId={title_id}&page=1"
    try:
        res = session.get(url, timeout=10)
        res.raise_for_status()
        articles = res.json().get("articleList", [])
        if not articles:
            return 0, 0
        latest = articles[0]
        no = int(latest.get("no", 0))
        rating_count = int(latest.get("starScoreCount", 0))
        return no, rating_count
    except Exception:
        return 0, 0


def get_episode_likes(session: requests.Session, title_id: int, no: int) -> int:
    """최신 회차 좋아요 수 조회"""
    if not no:
        return 0
    url = "https://common.like.naver.com/v1/search/contents"
    params = {"q": f"COMIC[{title_id}_{no}]"}
    try:
        res = session.get(url, params=params, timeout=10)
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
    """최신 회차 총 댓글 수 조회"""
    if not no:
        return 0
    url = "https://apis.naver.com/commentBox/cbox/web_naver_list_jsonp.json"
    params = {
        "ticket": "comic",
        "pool": "cbox3",
        "lang": "ko",
        "country": "KR",
        "objectId": f"{title_id}_{no}",
        "pageSize": 1,
        "page": 1,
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


def collect_all():
    session = requests.Session()
    session.headers.update(HEADERS)

    prev_favs = load_previous_favorites(PREV_CSV_PATH)

    list_url = "https://comic.naver.com/api/webtoon/titlelist/weekday"
    res = session.get(list_url, params={"order": ORDER_TYPE}, timeout=15)
    res.raise_for_status()
    title_list_map = res.json().get("titleListMap", {})

    rows = []
    metrics_cache = {}

    for eng_day, kor_day in DAY_MAP.items():
        webtoons = title_list_map.get(eng_day, [])
        if TOP_N_PER_DAY:
            webtoons = webtoons[:TOP_N_PER_DAY]

        print(f"\n[{kor_day}요웹툰] {len(webtoons)}개 수집 시작...")

        for rank, item in enumerate(webtoons, start=1):
            title_id = item.get("titleId")
            title_name = item.get("titleName", "").strip()

            if title_id in metrics_cache:
                fav_count, latest_no, likes, rating_count, comments = metrics_cache[title_id]
            else:
                fav_count = get_title_info(session, title_id)
                latest_no, rating_count = get_latest_episode(session, title_id)
                likes = get_episode_likes(session, title_id, latest_no)
                comments = get_episode_comments(session, title_id, latest_no)
                metrics_cache[title_id] = (fav_count, latest_no, likes, rating_count, comments)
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

    os.makedirs("data", exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    filename = f"data/webtoon_metrics_{today}.csv"
    fieldnames = [
        "titleId", "title", "day", "dayRank", "prevTotalRank",
        "likes", "ratingCount", "comments", "interestDelta",
        "favoriteCount", "latestNo",
    ]

    with open(filename, mode="w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"\n수집 완료! 총 {len(rows)}개 항목이 '{filename}'에 저장되었습니다.")


if __name__ == "__main__":
    collect_all()
