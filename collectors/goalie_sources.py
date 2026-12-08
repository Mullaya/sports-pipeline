"""하키 골리 보조 소스 — Flashscore 라인업 피드(df_li)가 2026-11 초부터 빈 응답이라 공식 API로 보완

  LIIGA : liiga.fi 공식 API (키 불필요)
          - 시즌 경기 목록: /api/v2/games?tournament=<runkosarja|playoffs>&season=<끝 연도>
          - 경기 상세: /api/v2/games/<season>/<id> → homeTeamPlayers/awayTeamPlayers 중 role=GOALIE, line=1 = 선발
          - 골리 개인 세이브 수는 없어 기존과 같이 팀 세이브/상대 유효슈팅으로 계산 (교체 시 합산값)
          - 경기별 기대득점(expectedGoals)도 같이 제공 → home_xg / away_xg
  AHL   : HockeyTech 공개 피드 (AHL 공식 사이트가 쓰는 공개 키)
          - 시즌 일정: modulekit/schedule, 경기 요약: statviewfeed/gameSummary
          - 골리별 TOI·유효슈팅·세이브·실점·선발 여부까지 제공 → NHL 형식과 같은 개인 기록

반환 형식: {"home": [goalie...], "away": [goalie...]} — 실패/매칭 불가 시 {}
"""
import json
import os
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]", "", s)


class _Base:
    def __init__(self, sleep: float = 0.3):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept": "application/json, */*"})
        self.sleep = sleep

    def _json(self, url: str, retries: int = 3):
        last = None
        for i in range(retries):
            try:
                r = self.s.get(url, timeout=30)
                if r.status_code == 200:
                    t = r.text.strip()
                    if t.startswith("(") and t.endswith(")"):      # HockeyTech JSONP
                        t = t[1:-1]
                    return json.loads(t)
                last = f"HTTP {r.status_code}"
            except Exception as e:
                last = str(e)
            time.sleep(2 * (i + 1))
        raise RuntimeError(f"요청 실패 {url}: {last}")


# ----------------------------------------------------------------------
class LiigaGoalies(_Base):
    API = "https://liiga.fi/api/v2"
    # Flashscore 팀명 → liiga.fi 팀명
    NAMES = {
        "Assat": "Ässät", "Hameenlinna": "HPK", "IFK Helsinki": "HIFK", "Karpat": "Kärpät",
        "Kiekko-Espoo": "K-Espoo", "TPS Turku": "TPS", "Vaasan Sport": "Sport",
    }
    TOURNAMENTS = ("runkosarja", "playoffs", "playout", "qualifications")

    def __init__(self, **kw):
        super().__init__(**kw)
        self._season = {}

    def _games(self, season: int) -> list:
        if season not in self._season:
            out = []
            for t in self.TOURNAMENTS:
                try:
                    out += self._json(f"{self.API}/games?tournament={t}&season={season}") or []
                except Exception:
                    pass
            self._season[season] = out
        return self._season[season]

    def find(self, start_utc: str, home: str, away: str):
        st = datetime.strptime(start_utc[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        season = st.year + 1 if st.month >= 7 else st.year       # liiga 시즌 = 끝 연도
        h, a = _norm(self.NAMES.get(home, home)), _norm(self.NAMES.get(away, away))
        for g in self._games(season):
            if _norm(g["homeTeam"]["teamName"]) != h or _norm(g["awayTeam"]["teamName"]) != a:
                continue
            gs = datetime.strptime(g["start"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
            if abs(gs - st) <= timedelta(hours=12):
                return season, g
        return None, None

    def goalies(self, start_utc: str, home: str, away: str) -> dict:
        season, g = self.find(start_utc, home, away)
        if not g:
            return {}
        d = self._json(f"{self.API}/games/{season}/{g['id']}")
        time.sleep(self.sleep)
        out = {"_xg": {"home": g["homeTeam"].get("expectedGoals"), "away": g["awayTeam"].get("expectedGoals")},
               "_source_id": g["id"]}
        for side, key in (("home", "homeTeamPlayers"), ("away", "awayTeamPlayers")):
            gks = [p for p in d.get(key) or [] if p.get("role") == "GOALIE" and not p.get("removed")]
            gks.sort(key=lambda p: (p.get("line") or 99))
            if gks and gks[0].get("line") == 1:
                p = gks[0]
                # Flashscore 표기(악센트 제거 'Lastname F.')와 맞춤 — 기존 기록과 이름이 이어지게
                nm = f'{p.get("lastName", "")} {p.get("firstName", "")[:1]}.'.strip()
                nm = unicodedata.normalize("NFKD", nm).encode("ascii", "ignore").decode()
                out[side] = {"name": nm,
                             "player_id": f'liiga:{p.get("id")}'}
        return out


# ----------------------------------------------------------------------
class AHLGoalies(_Base):
    BASE = "https://lscluster.hockeytech.com/feed/index.php"
    KEY = "key=50c2cd9b5e18e390&client_code=ahl"

    def __init__(self, **kw):
        super().__init__(**kw)
        self._seasons = None
        self._sched = {}
        self._teams = {}

    def _season_ids(self, date: str) -> list:
        """해당 날짜가 속한 시즌의 정규·플레이오프 season_id (올스타 제외)"""
        if self._seasons is None:
            d = self._json(f"{self.BASE}?feed=modulekit&view=seasons&{self.KEY}")
            self._seasons = d["SiteKit"]["Seasons"]
        y = int(date[:4]) if int(date[4:6]) >= 8 else int(date[:4]) - 1
        ids = []
        for s in self._seasons:
            nm = s.get("season_name", "")
            if "All-Star" in nm:
                continue
            if f"{y}-{str(y + 1)[2:]}" in nm or (f"{y + 1}" in nm and "Playoffs" in nm):
                ids.append(s["season_id"])
        return ids

    def _schedule(self, sid: str) -> list:
        if sid not in self._sched:
            d = self._json(f"{self.BASE}?feed=modulekit&view=schedule&season_id={sid}&{self.KEY}")
            self._sched[sid] = d["SiteKit"].get("Schedule") or []
            t = self._json(f"{self.BASE}?feed=modulekit&view=teamsbyseason&season_id={sid}&{self.KEY}")
            for tm in t["SiteKit"].get("Teamsbyseason") or []:
                self._teams[str(tm["id"])] = tm.get("name", "")
        return self._sched[sid]

    def _same(self, fs_name: str, tid: str) -> bool:
        a, b = _norm(fs_name), _norm(self._teams.get(str(tid), ""))
        return bool(a and b) and (a == b or b.startswith(a) or a.startswith(b))

    def goalies(self, date: str, home: str, away: str) -> dict:
        """date = 미국 동부 현지 경기일 YYYYMMDD"""
        iso = f"{date[:4]}-{date[4:6]}-{date[6:]}"
        gid = None
        for sid in self._season_ids(date):
            for g in self._schedule(sid):
                if g.get("date_played") == iso and self._same(home, g["home_team"]) \
                        and self._same(away, g["visiting_team"]):
                    gid = g["game_id"]
                    break
            if gid:
                break
        if not gid:
            return {}
        d = self._json(f"{self.BASE}?feed=statviewfeed&view=gameSummary&game_id={gid}&{self.KEY}&lang=en&site_id=0")
        time.sleep(self.sleep)
        out = {"_source_id": gid}
        for side, key in (("home", "homeTeam"), ("away", "visitingTeam")):
            rows = []
            for gk in (d.get(key) or {}).get("goalies") or []:
                st, info = gk.get("stats") or {}, gk.get("info") or {}
                toi = st.get("timeOnIce")
                if not toi and not gk.get("starting"):
                    continue                      # 등록만 된 백업
                mm = 0.0
                if toi and ":" in toi:
                    m, s = toi.split(":")[:2]
                    mm = round(int(m) + int(s) / 60, 2)
                sa, sv = st.get("shotsAgainst") or 0, st.get("saves") or 0
                rows.append({
                    "player_id": f'ahl:{info.get("id")}',
                    "name": f'{(info.get("firstName") or "")[:1]}. {info.get("lastName", "")}'.strip(),
                    "starter": bool(gk.get("starting")),
                    "toi": mm, "shots_against": sa, "saves": sv,
                    "goals_against": st.get("goalsAgainst"),
                    "sv_pct": round(sv / sa, 3) if sa else None,
                })
            rows.sort(key=lambda r: not r["starter"])
            out[side] = rows
        return out


# ---------------------------------------------------------------------------
# DEL — penny-del.org 시즌 골리 기록 표 (main.py에서 하루 1회 저장: data/DEL/goalies/)
# ---------------------------------------------------------------------------
DEL_HEADERS = {"User-Agent": UA}


def _ascii(s: str) -> str:
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()


def _short(first: str, last: str) -> str:
    """Flashscore 표기와 맞춤: 'Salonen D.' (악센트 제거)"""
    first, last = _ascii(first).strip(), _ascii(last).strip()
    return f"{last} {first[:1]}.".strip() if first else last


# ----------------------------------------------------------------------
# Liiga
# ----------------------------------------------------------------------
# Flashscore 팀명(정규화) → liiga.fi 팀명(정규화)
def del_season_slug(date: str) -> str:
    y, m = int(date[:4]), int(date[4:6])
    y1 = y if m >= 7 else y - 1
    return f"saison-{y1}-{str(y1 + 1)[2:]}"


def _cells(tr: str) -> list:
    out = []
    for td in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S):
        alt = re.search(r'(?:alt|title|data-team|aria-label)="([^"]+)"', td)
        link = re.search(r'(?:href|src)="([^"]+)"', td)
        txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", td)).strip()
        if not txt and alt:
            txt = alt.group(1).strip()
        if not txt and link:
            seg = [x for x in re.split(r"[/?#]", link.group(1)) if x]
            txt = re.sub(r"\.(svg|png|jpe?g|webp)$", "", seg[-1]) if seg else ""
        out.append(txt)
    return out


def _num(s: str):
    s = (s or "").replace("%", "").replace(",", ".").strip()
    try:
        return float(s) if "." in s else int(s)
    except ValueError:
        return None


def del_goalie_table(date: str) -> dict:
    url = f"https://www.penny-del.org/statistik/{del_season_slug(date)}/hauptrunde/goaliestats/basis"
    r = requests.get(url, headers=DEL_HEADERS, timeout=25)
    r.raise_for_status()
    m = re.search(r"<table.*?</table>", r.text, re.S)
    if not m:
        raise RuntimeError("DEL 골리 표를 찾지 못함")
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(0), re.S)
    head = _cells(rows[0]) if rows else []
    goalies = []
    for tr in rows[1:]:
        c = _cells(tr)
        if len(c) < 15:
            continue
        # 0 # | 1 Team | 2 # | 3 Spieler | 4 Nat | 5 POS | 6 GP | 7 Min. | 8 S | 9 N | 10 SO | 11 GT | 12 GTS | 13 SV | 14 SV%
        name = c[3]
        if "," in name:
            last, first = [x.strip() for x in name.split(",", 1)]
            name = _short(first, last)
        sv_pct = _num(c[14])
        if isinstance(sv_pct, (int, float)) and sv_pct > 1:
            sv_pct = round(sv_pct / 100, 4)
        goalies.append({
            "name": name, "raw_name": c[3], "team": c[1], "jersey": c[2], "nat": c[4],
            "gp": _num(c[6]), "toi": c[7], "w": _num(c[8]), "l": _num(c[9]), "so": _num(c[10]),
            "ga": _num(c[11]), "gaa": _num(c[12]), "saves": _num(c[13]), "sv_pct": sv_pct,
        })
    return {"date": date, "league": "DEL", "source": "penny-del.org", "header": head, "goalies": goalies}


# ----------------------------------------------------------------------
# SHL — 스웨덴 공식 기록(stats.swehockey.se) 시즌 골리표
#   Flashscore 라인업 피드(df_li_1_)가 2026-11부터 "0"만 반환 → 경기별 선발 골리 수집 불가.
#   대신 리그 골리표(SVS% 순)로 골리별 GPI·SV%·GAA 제공 (DEL 공식 골리표와 같은 형식)
# ----------------------------------------------------------------------
SWEHOCKEY = "https://stats.swehockey.se"
SHL_SWEHOCKEY_ID = os.getenv("SHL_SWEHOCKEY_ID", "20961")     # 2026-27 SHL 시즌 id
SHL_TEAM_CODES = {
    "BIF": "Brynas", "DIF": "Djurgarden", "FRÖ": "Frolunda", "FBK": "Farjestad", "HV71": "HV 71",
    "IFB": "IF Bjorkloven", "MIF": "Malmo", "LHC": "Linkoping", "LHF": "Lulea", "RBK": "Rogle",
    "SKE": "Skelleftea", "TIK": "Timra", "VÄX": "Vaxjo", "ÖHK": "Orebro",
}


def _swehockey_shl_id() -> str:
    """홈페이지에서 'SHL' 링크의 시즌 id 탐색 (실패 시 환경변수/기본값)"""
    try:
        t = requests.get(SWEHOCKEY + "/", headers=DEL_HEADERS, timeout=25).text
        for href, txt in re.findall(r'<a[^>]+href="[^"]*/ScheduleAndResults/(?:Live|Overview)/(\d+)"[^>]*>(.*?)</a>', t, re.S):
            if re.sub(r"<[^>]+>|\s|\(\d+\)", "", txt) == "SHL":
                return href
    except Exception:
        pass
    return SHL_SWEHOCKEY_ID


def shl_goalie_table(date: str) -> dict:
    sid = _swehockey_shl_id()
    url = f"{SWEHOCKEY}/Players/Statistics/LeadingGoaliesSVS/{sid}"
    r = requests.get(url, headers=DEL_HEADERS, timeout=25)
    r.raise_for_status()
    tables = [t for t in re.findall(r"<table.*?</table>", r.text, re.S) if "SVS%" in t]
    if not tables:
        raise RuntimeError("SHL 골리 표를 찾지 못함")
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", tables[-1], re.S)
    head, goalies = None, []
    for tr in rows:
        c = _cells(tr)
        if "SVS%" in c:
            head = c
            continue
        if not head or len(c) < len(head):
            continue
        d = dict(zip(head, c[-len(head):]))
        raw = d.get("Name", "")
        if not raw or not d.get("Team"):
            continue
        last, _, first = raw.partition(",")
        sv = _num(d.get("SVS%"))
        if isinstance(sv, (int, float)) and sv > 1:
            sv = round(sv / 100, 4)
        goalies.append({
            "name": _short(first, last), "raw_name": raw, "team_code": d["Team"],
            "team": SHL_TEAM_CODES.get(d["Team"], d["Team"]), "jersey": d.get("No"),
            "gp": _num(d.get("GPI")), "team_gp": _num(d.get("GP")), "toi": d.get("MIP"),
            "shots": _num(d.get("SOG")), "ga": _num(d.get("GA")), "gaa": _num(d.get("GAA")),
            "saves": _num(d.get("SVS")), "sv_pct": sv, "so": _num(d.get("SO")),
            "w": _num(d.get("W")), "l": _num(d.get("L")),
        })
    return {"date": date, "league": "SHL", "source": "stats.swehockey.se", "season_id": sid,
            "header": head, "goalies": goalies}


# ----------------------------------------------------------------------
# SHL — 경기별 선발 골리 (stats.swehockey.se 경기 리포트 'Goalkeeper Summary')
#   Flashscore 라인업 피드(df_li_1_)가 2026-11-12경부터 "0"만 반환해 SHL 경기별 골리가 비어 있었음.
#   시즌 일정 페이지에서 날짜·홈·원정 → 경기 id 를 찾고, 경기 리포트의 골리 요약(팀코드·이름·SV%·세이브/슈팅)을 읽는다.
#   팀별 첫 번째 골리 = 선발.
# ----------------------------------------------------------------------
class SHLGoalies:
    def __init__(self, sleep: float = 0.3):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA})
        self.sleep = sleep
        self._sched = None          # [(YYYYMMDD, home_raw, away_raw, game_id)]

    def _get(self, url: str) -> str:
        last = None
        for i in range(3):
            try:
                r = self.s.get(url, timeout=30)
                if r.status_code == 200:
                    r.encoding = "utf-8"
                    return r.text
                last = f"HTTP {r.status_code}"
            except Exception as e:
                last = str(e)
            time.sleep(2 * (i + 1))
        raise RuntimeError(f"요청 실패 {url}: {last}")

    @staticmethod
    def _flat(html_text: str) -> str:
        import html as _html
        return re.sub(r"\s+", " ", _html.unescape(html_text))

    def schedule(self) -> list:
        if self._sched is None:
            sid = _swehockey_shl_id()
            t = self._flat(self._get(f"{SWEHOCKEY}/ScheduleAndResults/Schedule/{sid}"))
            pat = re.compile(r">\s*(\d{4}-\d{2}-\d{2})\s*<|>\s*([^<>]+?)\s+-\s+([^<>]+?)\s*</td>\s*<td[^>]*>\s*"
                             r"<a href=\"\s*javascript:openonlinewindow\('/Game/Events/(\d+)'")
            cur, out = None, []
            for m in pat.finditer(t):
                if m.group(1):
                    cur = m.group(1).replace("-", "")
                elif cur:
                    out.append((cur, m.group(2).strip(), m.group(3).strip(), m.group(4)))
            self._sched = out
        return self._sched

    @staticmethod
    def _match(fs_name: str, swe_name: str) -> bool:
        a, b = _norm(fs_name), _norm(swe_name)
        return bool(a) and (a in b or b in a)

    def find(self, date: str, home: str, away: str):
        for d, h, a, gid in self.schedule():
            if d == date and self._match(home, h) and self._match(away, a):
                return gid
        return None

    def game_goalies(self, gid: str) -> list:
        t = self._flat(self._get(f"{SWEHOCKEY}/Game/Events/{gid}"))
        i = t.find("Goalkeeper Summary")
        if i < 0:
            return []
        j = t.find("<h3>", i + 20)
        blk = t[i: j if j > 0 else i + 4000]
        rows = re.findall(r"<td[^>]*>\s*([A-ZÅÄÖ0-9]{2,4})\s*</td>\s*<td[^>]*>\s*(\d+)\.\s*([^,<]+),\s*([^<]+?)\s*</td>\s*"
                          r"<td[^>]*>\s*<strong>\s*([\d,]+)%\s*</strong>\s*\((\d+)/(\d+)\)", blk)
        out = []
        for code, no, last, first, pct, sv, sa in rows:
            sv, sa = int(sv), int(sa)
            out.append({"team_code": code, "jersey": no, "name": _short(first, last), "raw_name": f"{last}, {first}",
                        "saves": sv, "shots_against": sa, "goals_against": max(sa - sv, 0),
                        "sv_pct": round(sv / sa, 3) if sa else None})
        return out

    def goalies(self, start_utc: str, home: str, away: str) -> dict:
        local = datetime.strptime(start_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) \
            .astimezone(ZoneInfo("Europe/Stockholm")).strftime("%Y%m%d")
        gid = self.find(local, home, away)
        if not gid:
            return {}
        time.sleep(self.sleep)
        res = {}
        for g in self.game_goalies(gid):
            team = SHL_TEAM_CODES.get(g["team_code"], g["team_code"])
            side = "home" if self._match(home, team) else "away" if self._match(away, team) else None
            if not side:
                continue
            res.setdefault(side, []).append({**g, "starter": not res.get(side)})
        if res:
            res["_swehockey_game_id"] = gid
        return res


# ----------------------------------------------------------------------
# DEL — 경기별 골리 역산 (공식 시즌 골리표의 전날 대비 변화)
#   Flashscore 라인업 피드 공백(2026-11-12~)으로 DEL 경기별 골리가 비어 있음.
#   매일 받는 penny-del.org 시즌 골리표를 직전 표와 비교 → GP가 늘어난 골리 = 그 사이 경기 출전.
#   ΔGA·Δ세이브로 그 경기 기록, ΔTOI가 가장 큰 골리 = 선발. 사이에 2경기 이상 치른 팀은 모호하므로 건너뜀.
# ----------------------------------------------------------------------
DEL_TEAM_IDS = {   # penny-del.org 로고 id → Flashscore 팀명 (2026-27 골리 명단으로 확인)
    "team_2": "Adler Mannheim", "team_3": "Eisbaren Berlin", "team_6": "Straubing Tigers",
    "team_7": "Iserlohn Roosters", "team_8": "Grizzly Wolfsburg", "team_9": "Bremerhaven",
    "team_11": "Kolner", "team_12": "Munchen", "team_13": "Augsburger Panther",
    "team_14": "Nurnberg Ice Tigers", "team_15": "Schwenninger", "team_44": "Frankfurt Lowen",
    "csm_team_1_7a9cf9eecf": "ERC Ingolstadt", "csm_team_5_1c690c0c1c": "Krefeld Pinguine",
}


def _toi_sec(s) -> int:
    try:
        m, sec = str(s).split(":")
        return int(m) * 60 + int(sec)
    except Exception:
        return 0


def del_assign_goalies(prev_tbl: dict, cur_tbl: dict, games: list) -> dict:
    """prev/cur: del_goalie_table 결과, games: 두 표 사이(prev 날짜 초과~cur 날짜 이하) 종료 경기.
    반환 {game_id: {"home": [...], "away": [...]}}"""
    prev = {(g["raw_name"], g["team"]): g for g in prev_tbl.get("goalies", [])}
    by_team = {}
    for g in cur_tbl.get("goalies", []):
        p = prev.get((g["raw_name"], g["team"])) or {}
        dgp = (g.get("gp") or 0) - (p.get("gp") or 0)
        if dgp <= 0:
            continue
        team = DEL_TEAM_IDS.get(g["team"])
        if not team:
            continue
        ga = max((g.get("ga") or 0) - (p.get("ga") or 0), 0)
        sv = max((g.get("saves") or 0) - (p.get("saves") or 0), 0)
        by_team.setdefault(team, []).append({
            "name": g["name"], "raw_name": g["raw_name"], "jersey": g.get("jersey"),
            "dgp": dgp, "toi_sec": _toi_sec(g.get("toi")) - _toi_sec(p.get("toi")),
            "goals_against": ga, "saves": sv, "shots_against": ga + sv,
            "sv_pct": round(sv / (ga + sv), 3) if ga + sv else None,
        })
    out = {}
    played = {}
    for gm in games:
        for side in ("home", "away"):
            played.setdefault(gm[f"{side}_team"], []).append(gm)
    for team, gks in by_team.items():
        gl = played.get(team, [])
        if len(gl) != 1 or any(x["dgp"] > 1 for x in gks):
            continue                       # 표 사이에 2경기 이상 → 모호
        gm = gl[0]
        side = "home" if gm["home_team"] == team else "away"
        gks.sort(key=lambda x: -x["toi_sec"])
        line = [{**{k: v for k, v in x.items() if k != "dgp"}, "starter": i == 0} for i, x in enumerate(gks)]
        out.setdefault(gm["game_id"], {})[side] = line
    return out
