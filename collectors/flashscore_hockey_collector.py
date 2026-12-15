"""유럽 하키 일별 경기 수집기 — Flashscore 피드 (키 불필요, x-fsign 공개 서명 사용)

대상 리그 (LEAGUES):
  DEL : 독일 PENNY DEL
  CZE : 체코 Tipsport Extraliga  (공식 hokej.cz는 GitHub Actions IP를 403 차단)
  LIIGA : 핀란드 Liiga
  SHL : 스웨덴 SHL
  ALH : 아시아리그 아이스하키 (HL안양·레드이글스·아이스벅스·그리츠·고베 등, 파일 날짜 = KST)
  AHL : 북미 AHL (파일 날짜 = 미국 동부 현지 날짜, NHL과 같은 기준)
  KHL : 지난 시즌 백필 전용 (KHL 모바일 API는 현재 시즌만 조회됨). 팀명은 KHL API 표기로 변환

수집 단위: 현지(중부유럽) 날짜 YYYYMMDD 하루치 완료 경기
- 경기 결과: 최종/정규시간 스코어, REG/OT/SO, 피리어드별 득점, 스테이지(정규/PO 등)
- 팀 경기 스탯: 유효슈팅, 세이브, 블록, PP골/기회, SH골, PIM, 페이스오프 승, 빈골문 골, 히트
- 골리: 라인업 기준 선발 골리 (팀 세이브/상대 유효슈팅으로 SA·GA·SV% — 교체 시 오차 가능)
  ※ 2026-11 초부터 Flashscore 라인업 피드가 빈 응답 → LIIGA는 liiga.fi 공식 API,
    AHL은 HockeyTech 공개 피드로 보완 (collectors/goalie_sources.py). LIIGA는 기대득점(xG)도 추가
- 득점 기록: 피리어드, 시간, 득점자, 어시스트

경기 목록은 '시즌 결과 목록'(결과 페이지 + tr_ 페이지네이션)에서 가져온다.
→ 날짜 창(-7~+7일) 제한이 있는 일별 피드와 달리 지난 시즌 적재·누락 재수집에 모두 쓸 수 있다.
  한 인스턴스 안에서는 시즌 목록을 캐시하므로 초기적재 때 시즌당 목록 요청은 몇 번뿐이다.

피드 형식: 레코드 '~' 구분, 필드 '¬' 구분, 키/값 '÷' 구분.
  AA=경기ID AD=시작(unix) AB=상태(3=종료) AC=종료유형(3 정규, 10 연장, 11 승부치기)
  AE/AF=홈/원정 AG/AH=최종 AT/AU=정규시간 BA·BC·BE / BB·BD·BF=1~3피리어드 BG/BH=연장
  ZA=대회명(스테이지 포함) ZEE=대회ID
"""
import re
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

from collectors.goalie_sources import LiigaGoalies, AHLGoalies, SHLGoalies

SITE = "https://www.flashscore.com"
FEED = "https://global.flashscore.ninja/2/x/feed/"
FSIGN = "SW9D1eZo"          # 사이트 설정(feed_sign)에 노출된 공개 값. 바뀌면 결과 페이지에서 재추출
LEAGUES = {
    "DEL": {"path": "hockey/germany/del", "country": "81", "tournament": "nVp0wiqd",
            "tz": "Europe/Berlin"},
    "CZE": {"path": "hockey/czech-republic/extraliga", "country": "62", "tournament": "QR1GYbvD",
            "tz": "Europe/Prague"},
    # country는 결과 페이지에서 추출, 실패 시 이 값 사용. tournament도 페이지 추출 우선
    "LIIGA": {"path": "hockey/finland/liiga", "country": "76", "tournament": None,
              "tz": "Europe/Helsinki"},
    "SHL": {"path": "hockey/sweden/shl", "country": "181", "tournament": None,
            "tz": "Europe/Stockholm"},
    # 북미 AHL — 날짜는 미국 동부 현지 기준(서부 경기 늦은 시작도 같은 날로 묶임)
    "AHL": {"path": "hockey/usa/ahl", "country": "200", "tournament": None,
            "tz": "America/New_York"},
    # 캐나다 주니어 OHL — 날짜는 미국 동부(토론토) 현지 기준
    "OHL": {"path": "hockey/canada/ohl", "country": "39", "tournament": None,
            "tz": "America/Toronto"},
    # 아시아리그 아이스하키 (한국·일본) — 파일 날짜 = KST(=JST) 현지 날짜. country는 결과 페이지에서 추출
    "ALH": {"path": "hockey/asia/asia-league", "country": None, "tournament": None,
            "tz": "Asia/Seoul"},
    # 파일 날짜는 기존 KHL 수집기와 같은 모스크바 날짜, 팀명은 KHL API 표기
    "KHL": {"path": "hockey/russia/khl", "country": "158", "tournament": "v9k3aY5F",
            "tz": "Europe/Moscow", "exhibition_teams": {"Russia"},
            "names": {
                "Avangard Omsk": "Avangard", "Bars Kazan": "Ak Bars", "Barys Astana": "Barys",
                "CSKA Moscow": "CSKA", "Cherepovets": "Severstal", "Dinamo Minsk": "Dinamo Mn",
                "Dynamo Moscow": "Dynamo Msk", "Khabarovsk": "Amur", "Lada": "Lada",
                "Lokomotiv Yaroslavl": "Lokomotiv", "Magnitogorsk": "Metallurg Mg",
                "Nizhny Novgorod": "Torpedo", "Niznekamsk": "Neftekhimik", "Novosibirsk": "Sibir",
                "SKA St. Petersburg": "SKA", "Salavat Ufa": "Salavat Yulaev", "Shanghai": "Dragons",
                "Kunlun": "Dragons", "Sochi": "HC Sochi", "Spartak Moscow": "Spartak",
                "Tractor Chelyabinsk": "Traktor", "Vladivostok": "Admiral",
                "Yekaterinburg": "Avtomobilist",
            }},
}

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


def _records(text: str) -> list:
    """피드 텍스트 → 레코드(dict) 리스트. 대회 헤더(ZA)는 뒤따르는 경기에 'ZA'로 붙여 준다."""
    out, za = [], None
    for blk in (text or "").split("~"):
        d = {}
        for kv in blk.split("¬"):
            if "÷" in kv:
                k, v = kv.split("÷", 1)
                d[k] = v
        if "ZA" in d:
            za = d["ZA"]
        if "AA" in d:
            d.setdefault("ZA", za or "")
            out.append(d)
    return out


def _int(x, default=None):
    try:
        return int(x)
    except Exception:
        return default


def _stage_type(za: str) -> str:
    s = (za or "").lower()
    if "pre-season" in s or "friendly" in s:
        return "PRE"
    if "play out" in s or "play-out" in s or "relegation" in s:
        return "RELEG"
    if "pre-play" in s or "play-in" in s:
        return "PLAYIN"
    if "play off" in s or "play-off" in s or "playoff" in s:
        return "PO"
    return "REG"


def season_years(date: str) -> tuple:
    """8월 이후는 그해 시작 시즌, 이전은 전년 시작 시즌"""
    d = datetime.strptime(date, "%Y%m%d")
    y = d.year if d.month >= 8 else d.year - 1
    return y, y + 1


class FlashscoreHockeyCollector:

    def __init__(self, league: str, sleep: float = 0.4):
        if league not in LEAGUES:
            raise ValueError(f"지원하지 않는 리그: {league}")
        self.league = league
        self.cfg = LEAGUES[league]
        self.tz = ZoneInfo(self.cfg["tz"])
        self.names = self.cfg.get("names", {})
        self._unmapped = set()
        self.sleep = sleep
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": UA, "Accept": "*/*"})
        self._season_cache = {}     # (y1, y2) -> {match_id: record}
        # Flashscore 라인업 피드가 비어 있는 북미 리그는 HockeyTech 공개 피드로 골리 보완
        self._gk = None
        if league == "OHL":
            from collectors.hockeytech_goalies import HockeyTechGoalies
            self._gk = HockeyTechGoalies(league)
        self._gk_source = {"LIIGA": LiigaGoalies, "AHL": AHLGoalies, "SHL": SHLGoalies}.get(league)
        self._gk_source = self._gk_source() if self._gk_source else None

    # ------------------------------------------------------------------
    def _get(self, url: str, feed: bool = False, retries: int = 3) -> str:
        headers = {"x-fsign": FSIGN, "Referer": SITE + "/", "Origin": SITE} if feed else {}
        last = None
        for i in range(retries):
            try:
                r = self.session.get(url, headers=headers, timeout=25)
                if r.status_code == 200:
                    return r.text
                last = f"HTTP {r.status_code}"
            except Exception as e:
                last = str(e)
            time.sleep(2 * (i + 1))
        raise RuntimeError(f"Flashscore 요청 실패 {url}: {last}")

    def season_matches(self, y1: int, y2: int) -> dict:
        """시즌 전체 경기 레코드 (결과 페이지 초기 데이터 + tr_ 페이지네이션)"""
        key = (y1, y2)
        if key in self._season_cache:
            return self._season_cache[key]

        # 컵대회처럼 시즌별 URL이 없는 대회는 최신 대회 페이지만 조회 (season_in_url=False)
        # 리그 개편으로 시즌마다 URL이 다른 대회(B리그: B1 → B.League Premier)는 season_paths로 지정
        path = self.cfg.get("season_paths", {}).get(y1, self.cfg["path"])
        if self.cfg.get("season_in_url", True):
            html, err = None, None
            # alt_paths: 리그명 변경 대비 대체 경로 (2026-12-15 추가)
            for p in [path, *self.cfg.get("alt_paths", [])]:
                try:
                    # season_fmt="y2": 단일 연도 시즌(대만 SBL 등, 1~6월 시즌) → '-{종료연도}'
                    suf = f"-{y2}" if self.cfg.get("season_fmt") == "y2" else f"-{y1}-{y2}"
                    html = self._get(f"{SITE}/{p}{suf}/results/")
                    if re.search(r"seasonId:\s*\d+", html):
                        if p != path:
                            print(f"  [{self.league}] 대체 경로 사용: {p}")
                        break
                except Exception as e:
                    err = e
                html = None
            if html is None:
                raise RuntimeError(f"{self.league} {y1}-{y2} 시즌 페이지를 찾지 못함 ({err})")
        else:
            html = self._get(f"{SITE}/{self.cfg['path']}/results/")
        sid = re.search(r"seasonId:\s*(\d+)", html)
        if not sid:
            raise RuntimeError(f"{self.league} {y1}-{y2} seasonId를 찾지 못함 (페이지 구조 변경?)")
        sid = sid.group(1)
        tour = re.search(r'tournament_id"\s*:\s*"(\w+)"', html)
        tour = tour.group(1) if tour else self.cfg.get("tournament")
        if not tour:
            raise RuntimeError(f"{self.league} tournament_id를 찾지 못함 (페이지 구조 변경?)")
        cty = re.search(r'country_?[iI]d"?\s*[:=]\s*"?(\d+)', html)
        country = cty.group(1) if cty else self.cfg["country"]
        if not country:
            raise RuntimeError(f"{self.league} country_id를 찾지 못함 (결과 페이지 구조 확인 필요)")
        total = re.search(r"allEventsCount:\s*(\d+)", html)

        recs = {}
        # 결과 페이지에는 initialFeeds["summary-results"](최근 스테이지 일부)와
        # initialFeeds['results'](최근 ~100경기)가 함께 심어져 있다 → 둘 다 읽는다
        for m in re.finditer(r"""initialFeeds\[["'](?:summary-)?results["']\]\s*=\s*\{\s*data:\s*`(.*?)`""", html, re.S):
            for r in _records(m.group(1)):
                recs.setdefault(r["AA"], r)
        for page in range(1, 30):
            text = self._get(f"{FEED}tr_4_{country}_{tour}_{sid}_{page}_0_en_2", feed=True)
            batch = _records(text)
            if not batch:
                break
            for r in batch:
                recs.setdefault(r["AA"], r)
            time.sleep(self.sleep)

        if total and len(recs) < int(total.group(1)):
            print(f"  [{self.league}] ⚠️ {y1}-{y2} 목록 {len(recs)}/{total.group(1)}경기만 확인됨")
        self._season_cache[key] = recs
        return recs

    # ------------------------------------------------------------------
    def collect_daily(self, date: str) -> dict:
        """date: YYYYMMDD (중부유럽 현지 경기 날짜)"""
        y1, y2 = season_years(date)
        games = []
        for rec in sorted(self.season_matches(y1, y2).values(), key=lambda r: _int(r.get("AD"), 0)):
            if rec.get("AB") != "3":          # 종료 경기만
                continue
            st = _int(rec.get("AD"))
            if not st:
                continue
            local = datetime.fromtimestamp(st, timezone.utc).astimezone(self.tz)
            if local.strftime("%Y%m%d") != date:
                continue
            try:
                games.append(self._build_game(rec))
            except Exception as e:
                print(f"  [{self.league}] 경기 {rec.get('AA')} 파싱 실패: {e}")
            time.sleep(self.sleep)
        if self._gk:
            for g in games:
                if g.get("home_goalies") and g.get("away_goalies"):
                    continue
                try:
                    got = self._gk.goalies(date, g["home_team"], g["away_team"])
                except Exception as e:
                    print(f"  [{self.league}] 골리 보완 실패 {g['home_team']}: {e}")
                    continue
                if got.get("home") or got.get("away"):
                    g["home_goalies"], g["away_goalies"] = got.get("home", []), got.get("away", [])
                    g["goalie_source"] = "hockeytech"
        if self._unmapped:
            print(f"  [{self.league}] ⚠️ 팀명 매핑 없음(원문 유지): {sorted(self._unmapped)}")
        return {"date": date, "league": self.league, "source": "flashscore", "games": games}

    def _name(self, raw: str) -> str:
        if not self.names:
            return raw
        if raw not in self.names and raw not in self.cfg.get("exhibition_teams", ()) and "Stars" not in raw:
            self._unmapped.add(raw)
        return self.names.get(raw, raw)

    # ------------------------------------------------------------------
    def _build_game(self, r: dict) -> dict:
        mid = r["AA"]
        hs, as_ = _int(r.get("AG"), 0), _int(r.get("AH"), 0)
        periods = []
        for i, (a, b) in enumerate((("BA", "BB"), ("BC", "BD"), ("BE", "BF")), 1):
            if a in r or b in r:
                periods.append({"period": i, "type": "REG", "home": _int(r.get(a), 0), "away": _int(r.get(b), 0)})
        reg_h = sum(p["home"] for p in periods)
        reg_a = sum(p["away"] for p in periods)
        if "AT" in r and "AU" in r:
            reg_h, reg_a = _int(r["AT"], reg_h), _int(r["AU"], reg_a)

        ac = r.get("AC")
        if ac == "11" or "RPA" in r:
            end_type = "SO"
        elif ac == "10" or (hs, as_) != (reg_h, reg_a):
            end_type = "OT"
        else:
            end_type = "REG"
        if "BG" in r or "BH" in r:
            periods.append({"period": 4, "type": "OT", "home": _int(r.get("BG"), 0), "away": _int(r.get("BH"), 0)})

        stats = self._stats(mid)
        time.sleep(self.sleep)
        starters = self._starting_goalies(mid)
        time.sleep(self.sleep)
        goals = self._goals(mid)

        h_st, a_st = stats.get("home", {}), stats.get("away", {})
        home, away = self._name(r.get("AE", "")), self._name(r.get("AF", ""))
        gtype = _stage_type(r.get("ZA"))
        if ({r.get("AE"), r.get("AF")} & set(self.cfg.get("exhibition_teams", ()))
                or any("Stars" in (r.get(k) or "") for k in ("AE", "AF"))):
            gtype = "EXHIB"      # 대표팀 친선·올스타전 — 집계 제외
        game = {
            "game_id": mid,
            "game_type": gtype,
            "stage": r.get("ZA", ""),
            "round": r.get("ER", ""),
            "start_utc": datetime.fromtimestamp(_int(r["AD"]), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "home_team": home,
            "away_team": away,
            "home_team_id": r.get("PX"),
            "away_team_id": r.get("PY"),
            "home_score": hs,
            "away_score": as_,
            "total_goals": hs + as_,
            "end_type": end_type,               # REG / OT / SO
            "reg_home_score": reg_h,            # 3-way(정규 60분) 판정용
            "reg_away_score": reg_a,
            "reg_total_goals": reg_h + reg_a,
            "winner": home if hs > as_ else away,
            "period_scores": periods,
            "home_stats": h_st,
            "away_stats": a_st,
            "home_goalies": self._goalie_line(starters.get("home"), opp=a_st, own=h_st),
            "away_goalies": self._goalie_line(starters.get("away"), opp=h_st, own=a_st),
            "goals": goals,
        }
        if self._gk_source and not (game["home_goalies"] and game["away_goalies"]):
            self.fill_goalies(game)
        return game

    def fill_goalies(self, game: dict) -> bool:
        """공식 소스로 빈 골리 기록 채우기 (기존 값이 있는 쪽은 유지). 채웠으면 True"""
        if not self._gk_source:
            return False
        try:
            if self.league == "AHL":
                local = datetime.strptime(game["start_utc"], "%Y-%m-%dT%H:%M:%SZ") \
                    .replace(tzinfo=timezone.utc).astimezone(self.tz).strftime("%Y%m%d")
                got = self._gk_source.goalies(local, game["home_team"], game["away_team"])
            else:
                got = self._gk_source.goalies(game["start_utc"], game["home_team"], game["away_team"])
        except Exception as e:
            print(f"  [{self.league}] 골리 보조 소스 실패 {game['game_id']}: {e}")
            return False
        if not got:
            return False
        h_st, a_st = game.get("home_stats") or {}, game.get("away_stats") or {}
        filled = False
        for side, opp, own in (("home", a_st, h_st), ("away", h_st, a_st)):
            if game.get(f"{side}_goalies") or side not in got:
                continue
            v = got[side]
            game[f"{side}_goalies"] = v if isinstance(v, list) else self._goalie_line(v, opp=opp, own=own)
            filled = filled or bool(game[f"{side}_goalies"])
        if got.get("_xg"):
            game["home_xg"], game["away_xg"] = got["_xg"].get("home"), got["_xg"].get("away")
        if filled:
            game["goalie_source"] = {"LIIGA": "liiga.fi", "AHL": "hockeytech", "SHL": "swehockey"}[self.league]
        return filled

    # ------------------------------------------------------------------
    STAT_KEYS = {
        "Shots on Goal": "shots", "Goalkeeper Saves": "saves", "Blocked shots": "blocked",
        "Power-play Goals": "pp_goals", "Shorthanded Goals": "sh_goals", "PIM": "pim",
        "Faceoffs Won": "fo_won", "Empty Net Goals": "en_goals", "Hits": "hits",
        "Penalties": "penalties",
    }

    def _stats(self, mid: str) -> dict:
        """경기 전체(Match) 섹션만 사용. PP 기회는 'Power-play PCT'의 (골/기회)에서 추출"""
        text = self._get(f"{FEED}df_st_1_{mid}", feed=True)
        home, away = {}, {}
        section = None
        for blk in text.split("~"):
            d = dict(kv.split("÷", 1) for kv in blk.split("¬") if "÷" in kv)
            if "SE" in d:
                section = d["SE"]
                continue
            if section != "Match" or "SG" not in d:
                continue
            name, hv, av = d["SG"], d.get("SH", ""), d.get("SI", "")
            if name in self.STAT_KEYS:
                k = self.STAT_KEYS[name]
                home[k], away[k] = _int(hv), _int(av)
            elif name == "Power-play PCT":
                for side, v in ((home, hv), (away, av)):
                    m = re.search(r"\((\d+)/(\d+)\)", v)
                    if m:
                        side["pp_opps"] = int(m.group(2))
        if not home:
            return {}
        return {"home": home, "away": away}

    def _starting_goalies(self, mid: str) -> dict:
        """라인업 'Line 1'의 (G) = 선발 골리. LC÷1 홈, LC÷2 원정"""
        try:
            text = self._get(f"{FEED}df_li_1_{mid}", feed=True)
        except Exception:
            return {}
        out, line, side = {}, None, None
        for blk in text.split("~"):
            d = dict(kv.split("÷", 1) for kv in blk.split("¬") if "÷" in kv)
            if "LB" in d:
                line = d["LB"]
            if "LC" in d:
                side = "home" if d["LC"] == "1" else "away"
            if line == "Line 1" and d.get("LR") == "(G)" and side and side not in out:
                out[side] = {"name": d.get("LI", ""), "player_id": d.get("LP")}
        return out

    @staticmethod
    def _goalie_line(starter, opp: dict, own: dict) -> list:
        if not starter:
            return []
        sa = opp.get("shots")
        saves = own.get("saves")
        if sa is None or saves is None:
            return [{**starter, "starter": True, "shots_against": None,
                     "goals_against": None, "saves": None, "sv_pct": None}]
        ga = max(sa - saves, 0)
        return [{**starter, "starter": True, "shots_against": sa, "goals_against": ga,
                 "saves": saves, "sv_pct": round(saves / sa, 3) if sa else None,
                 "note": "팀 세이브 기준(골리 교체 시 합산값)"}]

    def _goals(self, mid: str) -> list:
        """득점 이벤트: IK=Goal 레코드 + 뒤따르는 Assistance"""
        try:
            text = self._get(f"{FEED}df_sui_1_{mid}", feed=True)
        except Exception:
            return []
        goals, period = [], None
        for blk in text.split("~"):
            if blk.startswith("AC÷"):
                period = blk.split("¬")[0][3:]
                continue
            if not blk.startswith("III÷"):
                continue
            # 한 이벤트 안에 득점자·어시스트가 IF/IK 쌍으로 이어진다
            pairs = re.findall(r"IF÷([^¬]*)¬(?:[^~]*?)IK÷([^¬]*)", blk)
            kinds = [k for _, k in pairs]
            if not kinds or kinds[0] != "Goal":
                continue
            side = re.search(r"IA÷(\d)", blk)
            tm = re.search(r"IB÷([^¬]*)", blk)
            sc = re.search(r"INX÷(\d+)¬IOX÷(\d+)", blk)
            goals.append({
                "period": period,
                "time": tm.group(1) if tm else "",
                "team": "home" if side and side.group(1) == "1" else "away",
                "score": f"{sc.group(1)}:{sc.group(2)}" if sc else "",
                "author": pairs[0][0],
                "assists": [n for n, k in pairs[1:] if k.startswith("Assist")],
            })
        return goals
