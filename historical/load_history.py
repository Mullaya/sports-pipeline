import sys
import os
import time
from datetime import datetime, timedelta

# 루트 경로 추가
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from collectors.mlb_collector import MLBCollector
from collectors.kbo_collector import KBOCollector
from collectors.npb_collector import NPBCollector
from collectors.nhl_collector import NHLCollector
from collectors.nfl_collector import NFLCollector
from collectors.khl_collector import KHLCollector
from collectors.nba_collector import NBACollector
from collectors.nbl_collector import NBLCollector
from collectors.abl_statsapi import ABLCollector
from collectors.lmp_statsapi import LMPCollector
from collectors.kbl_collector import KBLCollector
from collectors.kovo_collector import KOVOCollector
from collectors.flashscore_hockey_collector import FlashscoreHockeyCollector
from collectors.flashscore_soccer import FlashscoreSoccer, SOCCER_LEAGUES
from collectors.flashscore_kbl import FlashscoreKBL
from uploader.github_uploader import GitHubUploader
from main import extract_player_data

def load_history(league: str, start: str, end: str):
    collectors = {
        "MLB": MLBCollector(),
        "KBO": KBOCollector(),
        "NPB": NPBCollector(),
        "NHL": NHLCollector(),
        "NFL": NFLCollector(),
        "KHL": KHLCollector(),
        "NBA": NBACollector(),
        "NBL": NBLCollector(),
        "ABL": ABLCollector(),
        "LMP": LMPCollector(),
        "KBL": KBLCollector(),
        "KOVO": KOVOCollector("KOVO"),
        "WKOVO": KOVOCollector("WKOVO"),
        "DEL": FlashscoreHockeyCollector("DEL"),
        "CZE": FlashscoreHockeyCollector("CZE"),
        "LIIGA": FlashscoreHockeyCollector("LIIGA"),
        "SHL": FlashscoreHockeyCollector("SHL"),
        "AHL": FlashscoreHockeyCollector("AHL"),
        "OHL": FlashscoreHockeyCollector("OHL"),
        "ALH": FlashscoreHockeyCollector("ALH"),
        # KHL 지난 시즌 백필: KHL 모바일 API는 현재 시즌만 조회되므로 Flashscore 사용, 저장은 KHL 폴더
        "KHL_FS": FlashscoreHockeyCollector("KHL"),
        "WKBL": FlashscoreKBL("WKBL"),
        # B리그: 2025-26은 B1, 2026-27부터 B.League Premier (경로는 수집기가 시즌별로 선택)
        "BLEAGUE": FlashscoreKBL("BLEAGUE"),
        "CBA": FlashscoreKBL("CBA"),
        **{lg: FlashscoreKBL(lg) for lg in ("EUROLEAGUE", "EUROCUP", "FIBAEC", "BCL", "SBL", "BNXT")},
    }
    # 축구(J1~J3·K1·K2): 해당 리그 요청 때만 생성 (Flashscore 시즌 목록 조회 비용)
    if league in SOCCER_LEAGUES:
        collectors[league] = FlashscoreSoccer(league)

    collector = collectors.get(league)
    if not collector:
        print(f"❌ 알 수 없는 리그: {league}")
        return

    uploader = GitHubUploader()
    folder = "KHL" if league == "KHL_FS" else league

    current = datetime.strptime(start, "%Y%m%d")
    end_dt = datetime.strptime(end, "%Y%m%d")

    success = 0
    fail = 0
    skip = 0

    print(f"===== {league} {start}~{end} 초기적재 시작 =====")

    while current <= end_dt:
        date_str = current.strftime("%Y%m%d")

        # SKIP_EXISTING=1: 이미 적재된 날짜는 건너뛰고 누락분만 채운다
        if os.getenv("SKIP_EXISTING") == "1" and (
                uploader.file_exists(folder, date_str, "historical")
                or uploader.file_exists(folder, date_str, "daily")):
            current += timedelta(days=1)
            continue

        try:
            data = collector.collect_daily(date_str)

            if data["games"]:
                ok = uploader.upload_json(data, folder, date_str, "historical")
                if ok:
                    success += 1
                else:
                    fail += 1

                # NHL/NFL/KHL/NBA/KBL은 선수 기록이 일별 파일에 포함되어 있어 별도 추출 불필요
                player_data = extract_player_data(data, league, date_str) if league not in ("NHL", "NFL", "KHL", "NBA", "NBL", "ABL", "LMP", "KBL", "KOVO", "WKOVO", "DEL", "CZE", "LIIGA", "SHL", "AHL", "OHL", "ALH", "KHL_FS", "WKBL", "BLEAGUE", "CBA", "EUROLEAGUE", "EUROCUP", "FIBAEC", "BCL", "SBL", "BNXT", *SOCCER_LEAGUES) else {"players": []}
                if player_data["players"]:
                    uploader.upload_json(
                        player_data, league, date_str, "historical_players"
                    )
            else:
                skip += 1

        except Exception as e:
            print(f"  ❌ {date_str} 실패: {e}")
            fail += 1

        current += timedelta(days=1)
        time.sleep(1)

    print(f"\n===== 완료 =====")
    print(f"성공: {success} | 실패: {fail} | 경기없음: {skip}")

if __name__ == "__main__":
    league = sys.argv[1]
    start = sys.argv[2]
    end = sys.argv[3]
    load_history(league, start, end)
