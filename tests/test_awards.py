"""Tests for torsdagsbar v3: aftentitler, forsinkelser, år, citater og profil.

Kører uden en Discord-forbindelse. Køres direkte:
    python tests/test_awards.py
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from datetime import date, datetime, time as t, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zoneinfo import ZoneInfo

from torsdagsbar.awards import (
    AwardRules,
    compute_night_awards,
    earned_badges,
    tally_for_user,
    typical_arrival_minutes,
)
from torsdagsbar.config import TorsdagsbarConfig
from torsdagsbar.database import Database, Night, Session
from torsdagsbar.period import Schedule
from torsdagsbar.stats import Engine
from torsdagsbar.votes import VoteOption, promise_window

TZ = ZoneInfo("Europe/Copenhagen")
SCHEDULE = Schedule(TZ)
BD = "2026-05-14"          # en torsdag
BAR_DATE = date(2026, 5, 14)

OPTIONS = [
    VoteOption("early", "🕖 Early Bird kl. 19:00–20:00", t(19, 0), t(20, 0)),
    VoteOption("t2000", "🕗 Mellem kl. 20:00–20:30", t(20, 0), t(20, 30)),
    VoteOption("t2030", "🕣 Mellem kl. 20:30–21:00", t(20, 30), t(21, 0)),
    VoteOption("e2100", "🕘 Efter 21:00 lol", t(21, 0), None),
    VoteOption("e2200", "🕙 Efter 22:00 lol", t(22, 0), None),
    VoteOption("nope", "❌ Jeg kommer ikke", None, None, absent=True),
]


def check(name, cond):
    print(f"  [{'OK ' if cond else 'FEJL'}] {name}")
    assert cond, name


# ---------------------------------------------------------------------------
# Hjælp til at bygge en aften
# ---------------------------------------------------------------------------
class NightBuilder:
    def __init__(self, bar_date: str = BD):
        self.bar_date = bar_date
        self.sessions: list[Session] = []
        self._id = 0

    def add(self, uid, name, jh, jm, lh, lm, next_day=False, day=None):
        """Tilføj en session i lokal tid."""
        self._id += 1
        d = day or date.fromisoformat(self.bar_date)
        j = datetime(d.year, d.month, d.day, jh, jm, tzinfo=TZ)
        end_day = d + timedelta(days=1) if next_day else d
        l = datetime(end_day.year, end_day.month, end_day.day, lh, lm, tzinfo=TZ)
        self.sessions.append(
            Session(self._id, uid, name, self.bar_date, 555, j, l,
                    int((l - j).total_seconds()), "auto")
        )
        return self

    def engine(self, min_minutes=5, cancelled=False, extra_sessions=None,
               require_company=False, open_bar=False):
        nights = {self.bar_date: Night(self.bar_date, cancelled, False, None, None)}
        sessions = self.sessions + list(extra_sessions or [])
        for s in sessions:
            nights.setdefault(s.bar_date, Night(s.bar_date, False, False, None, None))
        # open_bar=True: barens officielle åbning kl. 20:00 gælder (som i botten).
        open_of = (lambda d: SCHEDULE.open_of(date.fromisoformat(d))) if open_bar else None
        return Engine(sessions, nights, [], min_minutes * 60,
                      require_company=require_company, open_of=open_of)


def awards_for(builder, votes, rules=AwardRules(), **kw):
    eng = builder.engine(**kw)
    return eng, compute_night_awards(eng, builder.bar_date, votes, OPTIONS, SCHEDULE, rules)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
def test_king_and_marathon():
    print("\n== 👑 Aftenens konge (inkl. delt) og 🏃 Marathonmand ==")
    b = NightBuilder().add(1, "A", 19, 0, 22, 0).add(2, "B", 19, 0, 21, 0)
    _, a = awards_for(b, {})
    check("konge = A alene", a.kings == [1])
    check("kongens tid = 3 timer", a.king_seconds == 3 * 3600)
    check("ingen marathon under 5 timer", a.marathon == [])

    # Præcis lige tid -> delt titel
    b2 = NightBuilder().add(1, "A", 19, 0, 22, 0).add(2, "B", 19, 0, 22, 0)
    _, a2 = awards_for(b2, {})
    check("delt konge ved præcis lige tid", a2.kings == [1, 2])

    # Marathon: over 5 timer
    b3 = NightBuilder().add(1, "A", 19, 0, 1, 0, next_day=True).add(2, "B", 19, 0, 20, 0)
    _, a3 = awards_for(b3, {})
    check("A (6 timer) er marathonmand", [u for u, _ in a3.marathon] == [1])
    # Præcis 5 timer tæller ikke ("mere end 5 timer")
    b4 = NightBuilder().add(1, "A", 19, 0, 0, 0, next_day=True).add(2, "B", 19, 0, 20, 0)
    _, a4 = awards_for(b4, {})
    check("præcis 5 timer er IKKE marathon", a4.marathon == [])


def test_king_with_company_rule():
    """👑 med selskabskravet slået TIL – som i produktionen.

    Med selskabskravet får alle, der dækker hele det "sociale" tidsrum, præcis
    samme optjente tid. Uden en tiebreaker ville kronen derfor altid blive delt
    – også når den ene sad flere timer længere i baren.
    """
    print("\n== 👑 Aftenens konge med selskabskravet (produktion) ==")

    # A sad 4 timer, B kun 2. Begge optjener 2 timer (kun tiden sammen tæller),
    # men A var reelt længst i baren og skal have kronen alene.
    b = NightBuilder().add(1, "A", 19, 0, 23, 0).add(2, "B", 19, 0, 21, 0)
    _, a = awards_for(b, {}, require_company=True)
    check("begge optjener 2 timer", a.king_seconds == 2 * 3600)
    check("A får kronen alene (sad længst)", a.kings == [1])

    # Tre mand: A blev en time længere end de to andre.
    b2 = (NightBuilder()
          .add(1, "A", 19, 0, 1, 0, next_day=True)
          .add(2, "B", 19, 0, 0, 0, next_day=True)
          .add(3, "C", 19, 0, 0, 0, next_day=True))
    _, a2 = awards_for(b2, {}, require_company=True)
    check("A får kronen alene blandt tre", a2.kings == [1])

    # Ægte uafgjort: nøjagtig samme tid i baren -> delt krone.
    b3 = NightBuilder().add(1, "A", 19, 0, 23, 0).add(2, "B", 19, 0, 23, 0)
    _, a3 = awards_for(b3, {}, require_company=True)
    check("delt krone ved præcis samme tid i baren", a3.kings == [1, 2])

    # Man kan ikke vinde kronen på tid, man sad alene: A sad 2 timer, men var
    # alene den sidste time. C og D sad 3 timer sammen og optjener mest.
    b4 = (NightBuilder()
          .add(1, "A", 19, 0, 21, 0)
          .add(2, "B", 19, 0, 20, 0)
          .add(3, "C", 22, 0, 1, 0, next_day=True)
          .add(4, "D", 22, 0, 1, 0, next_day=True))
    _, a4 = awards_for(b4, {}, require_company=True)
    check("solo-tid giver ikke kronen", a4.kings == [3, 4])
    check("kronens tid = 3 timer med selskab", a4.king_seconds == 3 * 3600)

    # Ingen overlap overhovedet -> ingen optjent tid -> ingen konge, heller
    # ikke når minimumsgrænsen er sat til 0.
    b5 = NightBuilder().add(1, "A", 19, 0, 20, 0).add(2, "B", 21, 0, 23, 0)
    _, a5 = awards_for(b5, {}, require_company=True, min_minutes=0)
    check("ingen konge uden optjent tid", a5.kings == [])


def test_waiting_for_players():
    """⏳ Waiting for players... – den der sad længst alene i baren."""
    print("\n== ⏳ Waiting for players... ==")

    # A kom kl. 19 og sad alene til B kom kl. 21 -> 2 timers ventetid.
    b = NightBuilder().add(1, "A", 19, 0, 23, 0).add(2, "B", 21, 0, 23, 0)
    eng, a = awards_for(b, {}, require_company=True)
    check("A ventede 2 timer", a.waiting == [1] and a.waiting_seconds == 2 * 3600)
    check("B ventede ikke", eng.night_alone(BD).get(2, 0) == 0)

    # Ventetid både før og efter selskabet lægges sammen.
    b2 = NightBuilder().add(1, "A", 19, 0, 0, 0, next_day=True).add(2, "B", 20, 0, 23, 0)
    _, a2 = awards_for(b2, {}, require_company=True)
    check("1 time før + 1 time efter = 2 timers ventetid",
          a2.waiting == [1] and a2.waiting_seconds == 2 * 3600)

    # Den, der venter LÆNGST, vinder – delt ved præcis lige lang ventetid.
    # A og B sad hver en time alene på hver sit tidspunkt; C og D kom sammen.
    b3 = (NightBuilder()
          .add(1, "A", 19, 0, 20, 0)
          .add(2, "B", 21, 0, 22, 0)
          .add(3, "C", 23, 0, 1, 0, next_day=True)
          .add(4, "D", 23, 0, 1, 0, next_day=True))
    _, a3 = awards_for(b3, {}, require_company=True)
    check("delt ⏳ ved lige lang ventetid", a3.waiting == [1, 2])

    # Under grænsen tæller ikke.
    b4 = NightBuilder().add(1, "A", 19, 0, 23, 0).add(2, "B", 19, 10, 23, 0)
    _, a4 = awards_for(b4, {}, require_company=True)
    check("10 minutter alene er under grænsen", a4.waiting == [])

    # ... men gør det med en lavere grænse.
    _, a5 = awards_for(b4, {}, rules=AwardRules(alone_min_seconds=5 * 60),
                       require_company=True)
    check("med 5-minutters grænse tæller de 10 minutter", a5.waiting == [1])

    # Den, der sad alene og derfor IKKE kvalificerede sig, kan stadig få
    # titlen – det er jo netop dem, den handler om.
    b6 = (NightBuilder()
          .add(1, "A", 19, 0, 23, 0)
          .add(2, "B", 19, 0, 23, 0)
          .add(3, "Ensomme", 1, 0, 2, 30, day=BAR_DATE + timedelta(days=1)))
    eng6, a6 = awards_for(b6, {}, require_company=True)
    check("Ensomme kvalificerede sig ikke", 3 not in eng6.qualifiers(BD))
    check("men får ⏳ for 1,5 times ensom ventetid",
          a6.waiting == [3] and a6.waiting_seconds == 90 * 60)

    # Ventetiden er den samme, uanset om selskabskravet er slået til.
    _, a7 = awards_for(b, {}, require_company=False)
    check("ventetid uafhængig af selskabskravet", a7.waiting_seconds == 2 * 3600)


def test_early_bird_and_closer():
    print("\n== 🐦 Early Bird og 🦉 Lukkede baren ==")
    b = (NightBuilder()
         .add(1, "A", 19, 30, 22, 0)
         .add(2, "B", 19, 5, 21, 0)
         .add(3, "C", 20, 0, 2, 35, next_day=True))
    _, a = awards_for(b, {})
    check("early bird = B (19:05)", a.early_birds == [2])
    check("early bird-tidspunkt", a.early_bird_at.astimezone(TZ).strftime("%H:%M") == "19:05")
    # 🦉 gives til de sidste TO der går offline: C (02:35) og A (22:00).
    check("lukkede baren = A og C (de sidste to)", a.closers == [1, 3])
    check("lukketidspunkt = seneste afgang", a.closer_at.astimezone(TZ).strftime("%H:%M") == "02:35")

    # Uafgjort på næstsidste tidspunkt: alle med det tidspunkt kommer med.
    b2 = (NightBuilder()
          .add(1, "A", 19, 0, 2, 0, next_day=True)   # sidst ude 02:00
          .add(2, "B", 19, 0, 1, 0, next_day=True)   # næstsidst 01:00
          .add(3, "C", 19, 0, 1, 0, next_day=True)   # uafgjort 01:00
          .add(4, "D", 19, 0, 23, 0))                # tidligst ude 23:00
    _, a2 = awards_for(b2, {})
    check("lukkede baren ved uafgjort = A, B, C", a2.closers == [1, 2, 3])


def test_early_bird_shared_by_everyone():
    """🐦/🦉 må ikke deles af samtlige deltagere.

    Alle, der allerede sad i kanalen kl. 19:00, får præcis samme
    ankomsttidspunkt af trackeren, og alle der stadig sad der kl. 03:00 får
    samme afgang. Uden en regel ville hele baren dele begge titler.
    """
    print("\n== 🐦 Early Bird / 🦉 Lukkede baren deles ikke af alle ==")

    # Fem sad der fra 19:00 til 03:00 – nøjagtig samme ankomst OG afgang.
    b = NightBuilder()
    for uid in range(1, 6):
        b.add(uid, f"B{uid}", 19, 0, 3, 0, next_day=True)
    _, a = awards_for(b, {}, require_company=True)
    check("🐦 udelades når alle deler den", a.early_birds == [])
    check("🦉 udelades når alle deler den", a.closers == [])
    check("👑 gives stadig", a.kings != [])

    # Tre sad der fra start, to kom senere -> titlen beholdes for de tre.
    b2 = (NightBuilder()
          .add(1, "A", 19, 0, 23, 0)
          .add(2, "B", 19, 0, 23, 0)
          .add(3, "C", 19, 0, 23, 0)
          .add(4, "D", 20, 0, 23, 0)
          .add(5, "E", 21, 0, 22, 0))
    _, a2 = awards_for(b2, {}, require_company=True)
    check("🐦 beholdes når kun nogle deler den", a2.early_birds == [1, 2, 3])
    check("markeret som 'sad der allerede'", a2.early_bird_from_open is True)
    check("🦉 deles af de fire der blev til 23:00", a2.closers == [1, 2, 3, 4])
    check("🦉 er ikke ved vinduets slut", a2.closer_at_close is False)

    # Almindelig aften med forskellige tidspunkter -> uændret opførsel.
    b3 = (NightBuilder()
          .add(1, "A", 19, 30, 23, 0)
          .add(2, "B", 20, 0, 23, 30)
          .add(3, "C", 21, 0, 22, 0))
    _, a3 = awards_for(b3, {}, require_company=True)
    check("🐦 = den der kom først", a3.early_birds == [1])
    check("ikke markeret som 'sad der allerede'", a3.early_bird_from_open is False)
    check("🦉 = de to der gik sidst (B 23:30, A 23:00)", a3.closers == [1, 2])
    check("🦉 husker hver closers egen afgang",
          a3.closer_times[2].astimezone(TZ).strftime("%H:%M") == "23:30"
          and a3.closer_times[1].astimezone(TZ).strftime("%H:%M") == "23:00")
    from torsdagsbar import formatting as fmt
    felter = dict(fmt.award_fields(a3, lambda uid: f"U{uid}", TZ))
    check("🦉-teksten viser begge tider, sidst ude først",
          felter["🦉 Lukkede baren"] == "U2 (kl. 23:30), U1 (kl. 23:00)")

    # Kun to deltagere: begge er "de sidste to" og får titlen.
    b4 = (NightBuilder()
          .add(1, "A", 19, 30, 23, 0)
          .add(2, "B", 20, 0, 23, 30))
    _, a4 = awards_for(b4, {}, require_company=True)
    check("🦉 til begge ved kun to deltagere", a4.closers == [1, 2])

    # Teksten i opsummeringen forklarer hvorfor tidspunktet er ens.
    felter = dict(fmt.award_fields(a2, lambda u: f"B{u}", TZ))
    check("teksten nævner at de sad der allerede",
          "allerede" in felter["🐦 Early Bird"])


def test_early_bird_alone_before_opening():
    print("\n== 🐦 Early Bird for at sidde alene før 20:00 ==")
    # A sidder alene fra 19:10; B kommer først 20:30. A's tid før 20:00 tæller
    # ikke (intet selskab), men A var den første og får stadig Early Bird.
    b = (NightBuilder()
         .add(1, "A", 19, 10, 22, 0)
         .add(2, "B", 20, 30, 22, 0))
    eng, a = awards_for(b, {}, require_company=True, open_bar=True)
    check("A optjener 20:00-22:00 = 2t (alene 19:10-20:00 tæller ikke)",
          eng.qualifiers(BD).get(1) == 2 * 3600)
    check("A er Early Bird (19:10)", a.early_birds == [1])
    check("Early Bird-tidspunkt 19:10", a.early_bird_at.astimezone(TZ).strftime("%H:%M") == "19:10")
    check("A's ventetid tæller hele tiden alene (19:10-20:30)",
          eng.night_alone(BD).get(1) == 80 * 60)


def test_kept_promise():
    print("\n== 🎯 Holdt hvad du lovede ==")
    b = (NightBuilder()
         .add(1, "A", 20, 17, 23, 0)   # stemte 20:00-20:30 -> holdt
         .add(2, "B", 21, 30, 23, 0)   # stemte efter 21:00 -> holdt (åbent løfte)
         .add(3, "C", 20, 45, 23, 0)   # stemte 20:00-20:30 -> for sent
         .add(4, "D", 21, 0, 23, 0)    # stemte efter 22:00, men kom 21:00 -> holdt (før tid)
         .add(5, "E", 19, 59, 23, 0)   # stemte 20:00-20:30, kom 19:59 -> holdt (før tid)
         .add(6, "F", 20, 30, 23, 0))  # stemte 20:00-20:30, kom præcis 20:30 -> holdt
    votes = {1: "t2000", 2: "e2100", 3: "t2000", 4: "e2200", 5: "t2000", 6: "t2000"}
    _, a = awards_for(b, votes)
    check("A holdt (20:17 i 20:00-20:30)", 1 in a.kept_promise)
    check("B holdt (åbent løfte, kom efter 21)", 2 in a.kept_promise)
    check("C holdt IKKE (kom 20:45)", 3 not in a.kept_promise)
    check("D holdt (åbent løfte, at komme før tid tæller)", 4 in a.kept_promise)
    check("E holdt (kom 19:59 til 20:00-20:30 – før tid er ikke for sent)", 5 in a.kept_promise)
    check("E er ikke slow starter", all(uid != 5 for uid, _ in a.slow_starters))
    check("F holdt (præcis ved løftets slut)", 6 in a.kept_promise)


def test_surprise():
    print("\n== 🎭 Surprise! ==")
    b = NightBuilder().add(1, "A", 20, 0, 22, 0).add(2, "B", 20, 0, 22, 0)
    _, a = awards_for(b, {1: "nope", 2: "t2000"})
    check("A stemte 'kommer ikke' men kom", a.surprises == [1])
    check("B er ikke en surprise", 2 not in a.surprises)
    check("'kommer ikke' giver ikke forsinkelse", a.slow_starters == [])


def test_speedrun():
    print("\n== ⚡ Speedrun (eksemplet fra specifikationen) ==")
    # A: 7 min (tæller ikke), B: 14 min (vinder), C: 32 min
    b = (NightBuilder()
         .add(1, "A", 20, 0, 20, 7)
         .add(2, "B", 20, 0, 20, 14)
         .add(3, "C", 20, 0, 20, 32))
    _, a = awards_for(b, {})
    check("B (14 min) vinder speedrun", a.speedrun == [2])
    check("speedrun-tid = 14 min", a.speedrun_seconds == 14 * 60)
    check("A (7 min) tæller ikke", 1 not in a.speedrun)

    # Ingen over 10 min -> kategorien er tom
    b2 = NightBuilder().add(1, "A", 20, 0, 20, 6).add(2, "B", 20, 0, 20, 8)
    _, a2 = awards_for(b2, {})
    check("ingen gyldige besøg -> tom kategori", a2.speedrun == [])


def test_big_words_and_slow_starter():
    print("\n== 🤥 Store ord og 🐌 Slow starter ==")
    # Stemte 19:00-20:00, kom 22:47 -> 2t47m for sent
    b = (NightBuilder()
         .add(1, "A", 22, 47, 23, 30)
         .add(2, "B", 21, 30, 23, 30)   # stemte 20:00-20:30 -> 1t00m for sent
         .add(3, "C", 23, 0, 23, 30)    # stemte 'efter 21' -> ingen forsinkelse
         .add(4, "D", 23, 30, 23, 59))  # stemte nope -> ingen forsinkelse
    votes = {1: "early", 2: "t2000", 3: "e2100", 4: "nope"}
    _, a = awards_for(b, votes)
    ids = [u for u, _ in a.big_words]
    check("A (2t47m) får Store ord", ids == [1])
    check("forsinkelsen regnes fra løftets slut", a.big_words[0][1] == 2 * 3600 + 47 * 60)
    check("B (1 time) får IKKE Store ord", 2 not in ids)
    check("slow starter = A (største forsinkelse)", [u for u, _ in a.slow_starters] == [1])
    check("åbne løfter tæller ikke som forsinket", 3 not in [u for u, _ in a.slow_starters])
    check("'kommer ikke' tæller ikke som forsinket", 4 not in [u for u, _ in a.slow_starters])

    # Netop under 2 timer -> ingen Store ord, men stadig slow starter
    b2 = NightBuilder().add(1, "A", 21, 59, 23, 0).add(2, "B", 20, 0, 23, 0)
    _, a2 = awards_for(b2, {1: "early", 2: "t2000"})
    check("1t59m giver ikke Store ord", a2.big_words == [])
    check("men er stadig slow starter", [u for u, _ in a2.slow_starters] == [1])


def test_empty_and_cancelled():
    print("\n== Tomme kategorier og aflyste aftener ==")
    b = NightBuilder().add(1, "A", 20, 0, 20, 30).add(2, "B", 20, 0, 20, 30)
    _, a = awards_for(b, {})
    check("ingen marathon", a.marathon == [])
    check("ingen store ord", a.big_words == [])
    check("ingen surprise", a.surprises == [])
    check("men konge findes", bool(a.kings))

    _, a2 = awards_for(b, {}, cancelled=True)
    check("aflyst aften giver ingen titler", not a2.has_any)


def test_embed_omits_empty():
    print("\n== Opsummeringens embed udelader tomme kategorier ==")
    from torsdagsbar import formatting as fmt

    b = NightBuilder().add(1, "A", 20, 0, 22, 0).add(2, "B", 20, 0, 21, 0)
    eng, a = awards_for(b, {})
    felter = dict(fmt.award_fields(a, lambda u: f"Bruger{u}", TZ))
    check("👑 med", any("konge" in k for k in felter))
    check("🏃 udeladt", not any("Marathon" in k for k in felter))
    check("🎭 udeladt", not any("Surprise" in k for k in felter))
    check("🤥 udeladt", not any("Store ord" in k for k in felter))

    ns = eng.night_summary(BD)
    embed = fmt.summary_embed(ns, lambda u: f"Bruger{u}", TZ, awards=a)
    navne = [f.name for f in embed.fields]
    check("embed har konge-felt", any("konge" in n for n in navne))
    check("embed har ingen tomme kategorier", not any("Marathon" in n for n in navne))


def test_tally_and_badges():
    print("\n== Titel-tællere og 🎖️ badges ==")
    sessions, nights, votes_by_night = [], {}, {}
    sid = 0
    # 6 torsdage hvor A altid er konge og altid holder sit løfte
    for i, day in enumerate([7, 14, 21, 28, 4, 11]):
        month = 5 if day > 3 and i < 4 else 6
        d = date(2026, month, day)
        bd = d.isoformat()
        nights[bd] = Night(bd, False, False, None, None)
        for uid, name, hours in ((1, "A", 4), (2, "B", 1)):
            sid += 1
            j = datetime(d.year, d.month, d.day, 19, 30, tzinfo=TZ)
            l = j + timedelta(hours=hours)
            sessions.append(Session(sid, uid, name, bd, 555, j, l,
                                    int((l - j).total_seconds()), "auto"))
        votes_by_night[bd] = {1: "early", 2: "early"}

    eng = Engine(sessions, nights, [], 5 * 60, require_company=False)
    tally = tally_for_user(eng, 1, votes_by_night, OPTIONS, SCHEDULE)
    check("A var konge 6 gange", tally.king == 6)
    check("A holdt løftet 6/6", (tally.kept, tally.promised) == (6, 6))
    check("procent = 100", round(tally.kept_pct) == 100)

    badges = earned_badges(nights=6, longest_streak=6, tally=tally)
    navne = {b.name for b in badges}
    check("🔥 Streak-mester optjent", "Streak-mester" in navne)
    check("👑 Kongelig optjent", "Kongelig" in navne)
    check("🎯 Pålidelig optjent", "Pålidelig" in navne)
    check("🍻 Stamgæst IKKE optjent (kun 6 aftener)", "Stamgæst" not in navne)

    minutter = typical_arrival_minutes(eng, 1, SCHEDULE)
    check("typisk ankomst = 30 min efter 19:00", minutter == 30)
    from torsdagsbar import formatting as fmt
    check("vises som kl. 19:30", fmt.fmt_arrival_offset(minutter, 19, 0) == "kl. 19:30")


def test_poll_bar_date():
    """Afstemningen skal altid høre til den KOMMENDE torsdagsbar.

    Afstemningsdagen er indstillelig (POLL_WEEKDAY). Bruges den bagudrettede
    most_recent_bar_date, havner stemmerne under en bar, der allerede er
    overstået, og så kan hverken forsinkelsesbeskeder eller 🎯/🤥/🐌/🎭 udløses.
    """
    print("\n== Afstemningens bardato (POLL_WEEKDAY) ==")
    from datetime import date as _date
    baren = _date(2026, 5, 14)          # torsdag
    naeste = _date(2026, 5, 21)
    uge = {0: _date(2026,5,11), 1: _date(2026,5,12), 2: _date(2026,5,13),
           3: baren, 4: _date(2026,5,15), 5: _date(2026,5,16), 6: _date(2026,5,17)}

    # Afstemning kl. 15:00 mandag-torsdag hører til torsdagens bar.
    for wd in (0, 1, 2, 3):
        d = uge[wd]
        nu = datetime(d.year, d.month, d.day, 15, 0, tzinfo=TZ)
        check(f"afstemning ugedag {wd} -> {baren}", SCHEDULE.poll_bar_date(nu) == baren)

    # Fredag-søndag er torsdagens bar forbi: så gælder den næste.
    for wd in (4, 5, 6):
        d = uge[wd]
        nu = datetime(d.year, d.month, d.day, 15, 0, tzinfo=TZ)
        check(f"afstemning ugedag {wd} -> {naeste}", SCHEDULE.poll_bar_date(nu) == naeste)

    # Midt i baren (og efter midnat) hører stemmerne til den igangværende bar.
    check("torsdag 21:00 -> igangværende bar",
          SCHEDULE.poll_bar_date(datetime(2026,5,14,21,0,tzinfo=TZ)) == baren)
    check("fredag 01:00 (stadig i vinduet) -> samme bar",
          SCHEDULE.poll_bar_date(datetime(2026,5,15,1,0,tzinfo=TZ)) == baren)
    check("fredag 04:00 (vinduet lukket) -> næste bar",
          SCHEDULE.poll_bar_date(datetime(2026,5,15,4,0,tzinfo=TZ)) == naeste)


def test_set_total_correction():
    """'Sæt samlet tid' skal ramme præcis det tal, admin skriver.

    Kommandoen regnede før på summen af rå sessionsvarigheder. Med
    selskabskravet – og ved overlappende sessioner – er det et helt andet tal
    end det, statistikken viser, så resultatet blev forkert.
    """
    print("\n== /torsdagsbar korriger: 'Sæt samlet tid' ==")
    from torsdagsbar.database import Correction

    # A sad 19-01 (6 t), men kun 19-21 (2 t) sammen med B. Plus et overlap.
    b = (NightBuilder()
         .add(1, "A", 19, 0, 1, 0, next_day=True)
         .add(1, "A", 20, 0, 22, 0)
         .add(2, "B", 19, 0, 21, 0))
    nights = {BD: Night(BD, False, False, None, None)}

    def motor(corrections):
        return Engine(list(b.sessions), nights, list(corrections), 5 * 60,
                      require_company=True)

    e = motor([])
    check("motorens tal er 2 timer (ikke 6, ikke 8)", e.night_total(BD, 1) == 2 * 3600)

    for maal_min in (180, 60, 0, 300):
        current = motor([]).night_total(BD, 1)      # præcis som kommandoen gør
        delta = maal_min * 60 - current
        efter = motor([Correction(1, 1, BD, delta, "sat manuelt", 99)])
        check(f"sæt {maal_min} min rammer {maal_min} min",
              efter.night_total(BD, 1) == maal_min * 60)


def test_promise_window():
    print("\n== Løftevinduer ==")
    ws, _ = SCHEDULE.window_of(BAR_DATE)
    start, end = promise_window(OPTIONS[0], BAR_DATE, TZ, ws)
    check("early: 19:00-20:00 samme dag", start.hour == 19 and end.hour == 20)
    start2, end2 = promise_window(OPTIONS[3], BAR_DATE, TZ, ws)
    check("efter 21: start 21:00, ingen slut", start2.hour == 21 and end2 is None)
    start3, end3 = promise_window(OPTIONS[5], BAR_DATE, TZ, ws)
    check("'kommer ikke' har intet vindue", start3 is None and end3 is None)


async def test_year_periods():
    print("\n== 📅 Årsbaseret statistik ==")
    from torsdagsbar.module import TorsdagsbarModule

    with tempfile.TemporaryDirectory() as d:
        dbpath = Path(d) / "t.db"
        cfg = TorsdagsbarConfig(enabled=True, server_id=1, voice_channel_ids=[2],
                                summary_channel_id=3, schedule=SCHEDULE, db_path=dbpath)
        db = Database(dbpath)

        class C:
            def get_channel(self, i): return None
            def get_guild(self, i): return None

        mod = TorsdagsbarModule(C(), cfg, db, vote_options=OPTIONS)
        mod.tracker.now = lambda: datetime(2026, 5, 14, 20, 0, tzinfo=TZ)

        check("standard er i år", mod.period_bounds("i_år")[:2] == ("2026-01-01", "2026-12-31"))
        check("sidste år", mod.period_bounds("sidste_år")[:2] == ("2025-01-01", "2025-12-31"))
        check("år overtrumfer periode", mod.period_bounds("hele_perioden", 2024)[:2]
              == ("2024-01-01", "2024-12-31"))
        check("hele perioden er ubegrænset", mod.period_bounds("hele_perioden")[:2] == (None, None))

        # Statistik nulstilles pr. år, men gamle år kan stadig slås op
        for år, timer in ((2025, 3), (2026, 1)):
            j = datetime(år, 5, 14, 19, 0, tzinfo=TZ)
            for uid in (1, 2):
                db.add_manual_session(uid, f"U{uid}", date(år, 5, 14), j,
                                      j + timedelta(hours=timer))
        eng = await mod.build_engine()
        i_år = eng.user_stats(1, "2026-01-01", "2026-12-31")
        sidste_år = eng.user_stats(1, "2025-01-01", "2025-12-31")
        alt = eng.user_stats(1)
        check("i år = 1 time", i_år.total_seconds == 3600)
        check("sidste år = 3 timer (bevaret)", sidste_år.total_seconds == 3 * 3600)
        check("hele perioden = 4 timer", alt.total_seconds == 4 * 3600)
        check("streak løber over nytår", eng.streak(1).current == 2)
        db.close()


async def test_late_notices():
    print("\n== ⏰ 'Du er sent på den' ==")
    from torsdagsbar.module import TorsdagsbarModule

    with tempfile.TemporaryDirectory() as d:
        dbpath = Path(d) / "t.db"
        cfg = TorsdagsbarConfig(enabled=True, server_id=1, voice_channel_ids=[2],
                                summary_channel_id=3, schedule=SCHEDULE, db_path=dbpath)
        db = Database(dbpath)
        sendt = []

        class FakeChannel:
            async def send(self, content=None, **kw):
                sendt.append(content)

        class C:
            def get_channel(self, i): return FakeChannel()
            def get_guild(self, i): return None

        mod = TorsdagsbarModule(C(), cfg, db, vote_options=OPTIONS)

        # 1=early(deadline 20:00), 2=efter 21 (åbent), 3=kommer ikke, 4=early men ankommet
        db.replace_votes(BAR_DATE, {1: "early", 2: "e2100", 3: "nope", 4: "early"}, "native")
        j = datetime(2026, 5, 14, 19, 30, tzinfo=TZ)
        db.add_manual_session(4, "Ankommet", BAR_DATE, j, j + timedelta(hours=1))

        mod.tracker.now = lambda: datetime(2026, 5, 14, 19, 55, tzinfo=TZ)
        await mod._maybe_send_late_notices()
        check("før deadline sendes intet", sendt == [])

        mod.tracker.now = lambda: datetime(2026, 5, 14, 20, 1, tzinfo=TZ)
        await mod._maybe_send_late_notices()
        check("præcis én besked efter deadline", len(sendt) == 1)
        check("beskeden tagger den rigtige bruger", "<@1>" in sendt[0])
        check("åbent løfte får ingen besked", "<@2>" not in " ".join(sendt))
        check("'kommer ikke' får ingen besked", "<@3>" not in " ".join(sendt))
        check("allerede ankommet får ingen besked", "<@4>" not in " ".join(sendt))

        await mod._maybe_send_late_notices()
        check("sender ikke igen (én pr. bruger pr. aften)", len(sendt) == 1)

        # Uden for karensvinduet
        db2path = Path(d) / "t2.db"
        db2 = Database(db2path)
        cfg2 = TorsdagsbarConfig(enabled=True, server_id=1, voice_channel_ids=[2],
                                 summary_channel_id=3, schedule=SCHEDULE, db_path=db2path,
                                 late_grace_minutes=90)
        sendt2 = []

        class FakeChannel2:
            async def send(self, content=None, **kw): sendt2.append(content)

        class C2:
            def get_channel(self, i): return FakeChannel2()
            def get_guild(self, i): return None

        mod2 = TorsdagsbarModule(C2(), cfg2, db2, vote_options=OPTIONS)
        db2.replace_votes(BAR_DATE, {1: "early"}, "native")
        mod2.tracker.now = lambda: datetime(2026, 5, 14, 23, 0, tzinfo=TZ)  # 3 t efter
        await mod2._maybe_send_late_notices()
        check("uden for karensvinduet sendes intet", sendt2 == [])
        db.close(); db2.close()


async def test_vote_sync():
    print("\n== Stemme-synk fra Discords indbyggede poll ==")
    from torsdagsbar.votes import sync_native_votes

    with tempfile.TemporaryDirectory() as d:
        db = Database(Path(d) / "t.db")

        class FakeVoter:
            def __init__(self, uid, bot=False): self.id = uid; self.bot = bot

        class FakeAnswer:
            def __init__(self, text, voters): self.text = text; self._voters = voters
            def voters(self):
                async def gen():
                    for v in self._voters:
                        yield v
                return gen()

        class FakePoll:
            def __init__(self, answers): self.answers = answers

        class FakeMessage:
            def __init__(self, poll): self.poll = poll

        class FakeChannel:
            def __init__(self, msg): self._msg = msg
            async def fetch_message(self, mid): return self._msg

        poll = FakePoll([
            FakeAnswer(OPTIONS[0].label, [FakeVoter(1), FakeVoter(99, bot=True)]),
            FakeAnswer(OPTIONS[1].label, [FakeVoter(2)]),
            FakeAnswer(OPTIONS[2].label, []),
            FakeAnswer(OPTIONS[3].label, [FakeVoter(3)]),
            FakeAnswer(OPTIONS[4].label, []),
            FakeAnswer(OPTIONS[5].label, [FakeVoter(4)]),
        ])

        class C:
            def get_channel(self, i): return FakeChannel(FakeMessage(poll))

        n = await sync_native_votes(C(), db, BAR_DATE, OPTIONS,
                                    {"channel_id": 1, "message_id": 2, "mode": "native"})
        votes = db.votes_for_night(BD)
        check("4 stemmer synket (botten sprunget over)", n == 4)
        check("stemmerne mappet korrekt",
              votes == {1: "early", 2: "t2000", 3: "e2100", 4: "nope"})
        check("botten er ikke med", 99 not in votes)

        # Skift af stemme overskriver
        poll.answers[0]._voters = []
        poll.answers[2]._voters = [FakeVoter(1)]
        await sync_native_votes(C(), db, BAR_DATE, OPTIONS,
                                {"channel_id": 1, "message_id": 2, "mode": "native"})
        check("ændret stemme overskriver", db.votes_for_night(BD)[1] == "t2030")
        db.close()


async def test_quotes_and_profile():
    print("\n== 💬 Citat-bog og 🪪 profilkort ==")
    from torsdagsbar.module import TorsdagsbarModule
    from torsdagsbar import formatting as fmt

    with tempfile.TemporaryDirectory() as d:
        dbpath = Path(d) / "t.db"
        cfg = TorsdagsbarConfig(enabled=True, server_id=1, voice_channel_ids=[2],
                                summary_channel_id=3, schedule=SCHEDULE, db_path=dbpath)
        db = Database(dbpath)

        class C:
            def get_channel(self, i): return None
            def get_guild(self, i): return None

        mod = TorsdagsbarModule(C(), cfg, db, vote_options=OPTIONS)
        mod.tracker.now = lambda: datetime(2026, 5, 20, 12, 0, tzinfo=TZ)

        qid = db.add_quote(11, "Slog alle de andre ihjel med kniv", 22)
        db.add_quote(11, "Jeg er helt ædru", 33)
        quotes = db.quotes_for(11)
        check("2 citater gemt", len(quotes) == 2)
        check("nyeste først", quotes[0].text == "Jeg er helt ædru")
        check("husker hvem der tilføjede", quotes[1].added_by == 22)
        check("husker datoen", quotes[1].created_at is not None)

        e = fmt.quote_embed(quotes[1], lambda u: f"Bruger{u}", TZ)
        check("citat-embed viser teksten", "kniv" in e.description)
        e2 = fmt.quotes_embed(quotes, 11, lambda u: f"Bruger{u}", TZ, 0, 1, 5)
        check("liste-embed viser begge", e2.description.count("”") == 4)
        tom = fmt.quotes_embed([], 11, lambda u: f"Bruger{u}", TZ, 0, 1, 5)
        check("tom liste giver venlig besked", "ingen citater" in tom.description)

        # Profilkort
        for uge, dag in enumerate((7, 14, 21)):
            j = datetime(2026, 5, dag, 19, 30, tzinfo=TZ)
            for uid in (11, 12):
                db.add_manual_session(uid, f"U{uid}", date(2026, 5, dag), j,
                                      j + timedelta(hours=3 if uid == 11 else 1))
            db.upsert_vote(date(2026, 5, dag), 11, "early", "native")

        class FakeTarget:
            id = 11
            display_name = "Christian"
            display_avatar = None

        embed = await mod.build_profile(FakeTarget(), "2026-01-01", "2026-12-31", "I år (2026)")
        navne = [f.name for f in embed.fields]
        check("profil har samlet tid", any("Samlet tid" in n for n in navne))
        check("profil har torsdagsbarer", any("Torsdagsbarer" in n for n in navne))
        check("profil har streak", any("Streak" in n for n in navne))
        check("profil har typisk ankomst", any("Typisk ankomst" in n for n in navne))
        check("profil har holdt-hvad-du-lovede", any("lovede" in n for n in navne))
        check("profil har titler", any("Titler" in n for n in navne))
        check("profil har citater", any("Citater" in n for n in navne))
        db.close()


def test_all_submodules_eagerly_imported():
    """Alle undermoduler skal indlæses ved 'import torsdagsbar'.

    Et modul, der kun importeres inde i en funktion, bliver ikke fundet af
    PyInstallers statiske analyse og ryger derfor ikke med i .exe-filen. Det
    ramte os i praksis: commands.py manglede i buildet, så /torsdagsbar, /quote
    og /quotes forsvandt fra Discord, mens resten af botten kørte videre.
    """
    import importlib, sys

    for navn in list(sys.modules):
        if navn.startswith("torsdagsbar"):
            del sys.modules[navn]
    importlib.import_module("torsdagsbar")

    forventet = {
        "awards", "commands", "config", "database", "formatting",
        "module", "period", "stats", "tracker", "votes",
    }
    indlæst = {
        n.split(".", 1)[1] for n in sys.modules
        if n.startswith("torsdagsbar.") and "." not in n.split(".", 1)[1]
    }
    manglende = forventet - indlæst
    check(f"alle {len(forventet)} undermoduler indlæses ved import (mangler: {manglende or 'ingen'})",
          not manglende)


async def test_year_review():
    print("\n== 🎆 Årsopsummering og aflyste uger ==")
    from torsdagsbar.module import TorsdagsbarModule
    from torsdagsbar.commands import build_group
    import torsdagsbar.module as M

    with tempfile.TemporaryDirectory() as d:
        dbpath = Path(d) / "t.db"
        cfg = TorsdagsbarConfig(enabled=True, server_id=1, voice_channel_ids=[2],
                                summary_channel_id=3, schedule=SCHEDULE, db_path=dbpath)
        db = Database(dbpath)
        sendt = []

        class FakeText:
            async def send(self, **kw): sendt.append(kw)

        class C:
            def get_channel(self, i): return FakeText()
            def get_guild(self, i): return None

        orig = M.discord.TextChannel
        M.discord.TextChannel = FakeText  # så isinstance(kanal, TextChannel) er sand
        try:
            mod = TorsdagsbarModule(C(), cfg, db, vote_options=OPTIONS)

            def sess(uid, day, jh, lh, år=2026, måned=5):
                j = datetime(år, måned, day, jh, 0, tzinfo=TZ)
                slut = datetime(år, måned, day, lh, 0, tzinfo=TZ)
                db.add_manual_session(uid, f"U{uid}", date(år, måned, day), j, slut)

            # 7/5: U1 19-23 (4t, alene efter 21 tæller efter 20:00), U2 19-21 (2t)
            sess(1, 7, 19, 23); sess(2, 7, 19, 21)
            # 14/5: U1 2t, U2 2t, U3 3t = årets bedste aften (7t, 3 deltagere)
            sess(1, 14, 20, 22); sess(2, 14, 20, 22); sess(3, 14, 20, 23)
            # 21/5: U2 og U3 1t hver – delt konge
            sess(2, 21, 20, 21); sess(3, 21, 20, 21)
            # 2025 må ikke tælle med i 2026
            sess(1, 15, 19, 23, år=2025)
            db.set_cancelled(date(2026, 12, 24), True, "juleaften")
            db.set_cancelled(date(2026, 12, 31), True, "nytårsaften")

            engine = await mod.build_engine()
            from torsdagsbar.awards import compute_year_review
            r = compute_year_review(engine, 2026, {}, OPTIONS, SCHEDULE, mod.award_rules)
            check("3 tællende torsdagsbarer i 2026", r.nights == 3)
            check("2 aflyste torsdage", r.cancelled == 2)
            check("3 deltagere", r.participants == 3)
            check("samlet tid 15t (2025 tæller ikke med)", r.total_seconds == 15 * 3600)
            check("mest samlet tid = U1 (6t)", [x.user_id for x in r.most_time] == [1])
            check("flest torsdagsbarer = U2 (3)", [x.user_id for x in r.most_nights] == [2])
            check("hovedlisten efter samlet tid starter med U1",
                  [x.user_id for x in r.top_total][0] == 1
                  and [x.total_seconds for x in r.top_total] == sorted(
                      (x.total_seconds for x in r.top_total), reverse=True))
            check("leaderboard efter gennemsnit: U1, U3, U2",
                  [x.user_id for x in r.top_average] == [1, 3, 2])
            check("årets bedste aften = 14/5", r.best_night.bar_date == "2026-05-14")
            check("flest deltagere = 3 (14/5)",
                  (r.most_participants, r.most_participants_dates) == (3, ["2026-05-14"]))
            check("længste aften = U1 4t (7/5)",
                  (r.longest_night_seconds, r.longest_night_holders) == (4 * 3600, [(1, "2026-05-07")]))
            konger = {navn: (v, n) for _, navn, v, n in r.title_leaders}
            check("flest kongetitler = U3 (2 gange)", konger.get("Aftenens konge") == ([3], 2))
            check("ingen 🎯 uden nok løfter", r.reliable is None)

            mod.name_of = lambda uid: f"U{uid}"
            _, embed = await mod.build_year_review(2026)
            felter = {f.name: f.value for f in embed.fields}
            check("embed-titel nævner 2026", "2026" in embed.title)
            check("beskrivelsen nævner 3 torsdagsbarer og 2 aflyst",
                  "3 torsdagsbarer" in embed.description and "2 aflyst" in embed.description)
            check("hovedleaderboardet er samlet tid med medaljer",
                  felter["🏆 Årets leaderboard (samlet tid)"].startswith("🥇 U1 — **6t"))
            check("gennemsnit vises som sekundær liste",
                  felter["📊 Bedste gennemsnit"].startswith("**1.** U1")
                  and "pr. gang" in felter["📊 Bedste gennemsnit"])
            navne = [f.name for f in embed.fields]
            check("alle 3 deltagere står på begge lister",
                  len(r.top_total) == 3 and len(r.top_average) == 3
                  and felter["🏆 Årets leaderboard (samlet tid)"].count("\n") == 2
                  and felter["📊 Bedste gennemsnit"].count("\n") == 2)
            from torsdagsbar.formatting import _liste_felt
            lange = [f"**{i}.** {'x' * 90}" for i in range(1, 31)]
            afkortet = _liste_felt(lange)
            check("meget lange lister afkortes under Discords grænse",
                  len(afkortet) <= 1024 and afkortet.endswith("flere"))
            ni = [f"🥇 Navn{i} — **55t 19m** · 19 torsdagsbarer" for i in range(9)]
            check("9 deltagere passer uden afkortning", _liste_felt(ni) == "\n".join(ni))
            check("samlet tid står før gennemsnit",
                  navne.index("🏆 Årets leaderboard (samlet tid)") < navne.index("📊 Bedste gennemsnit"))
            check("bedste aften vises", "14. maj" in felter["🌟 Årets bedste aften"])
            check("flest torsdagsbarer vises med enhed",
                  felter["🍻 Flest torsdagsbarer"] == "U2 — 3 torsdagsbarer")
            check("titler vises", "👑 Aftenens konge: U3 (2 gange)" in felter["🏅 Årets titler"])
            check("footer fortæller hvordan året slås op igen", "år:2026" in embed.footer.text)
            check("inden for Discords grænser",
                  len(embed) <= 6000 and len(embed.fields) <= 25
                  and all(len(f.value) <= 1024 for f in embed.fields))

            _, tom = await mod.build_year_review(2024)
            check("tomt år giver venlig besked", "Ingen torsdagsbarer" in tom.description)

            # Standardåret: i år – eller sidste år i starten af januar.
            mod.tracker.now = lambda: datetime(2026, 12, 18, 12, 0, tzinfo=TZ)
            check("18/12-2026: standard er 2026", mod.default_review_year(engine) == 2026)
            mod.tracker.now = lambda: datetime(2027, 1, 2, 12, 0, tzinfo=TZ)
            check("2/1-2027: standard er stadig 2026", mod.default_review_year(engine) == 2026)

            # Kommandoen: forhåndsvisning (kun admin) og send:True.
            mod.tracker.now = lambda: datetime(2026, 12, 18, 12, 0, tzinfo=TZ)
            mod.is_admin = lambda interaction: True
            svar = []

            class Resp:
                async def defer(self, **kw): pass
                async def send_message(self, *a, **kw): svar.append(kw)

            class Follow:
                async def send(self, content=None, **kw): svar.append({"content": content, **kw})

            class It:
                response = Resp()
                followup = Follow()

            cmd = build_group(mod).get_command("årsafslutning")
            await cmd.callback(It(), år=None, send=False)
            check("forhåndsvisning er kun for admin selv",
                  svar[-1].get("ephemeral") is True and svar[-1]["embed"].title.endswith("2026"))
            check("forhåndsvisning sender intet i kanalen", sendt == [])
            await cmd.callback(It(), år=None, send=True)
            check("send:True poster i opsummeringskanalen",
                  len(sendt) == 1 and "2026" in sendt[0]["embed"].title)
            check("admin får en privat bekræftelse",
                  "✅" in (svar[-1]["content"] or "") and svar[-1].get("ephemeral") is True)

            # Aflyste uger: afstemningen skal springes over.
            torsdag_24 = datetime(2026, 12, 24, 15, 0, tzinfo=TZ)
            tirsdag_29 = datetime(2026, 12, 29, 15, 0, tzinfo=TZ)  # handler om 31/12
            torsdag_17 = datetime(2026, 12, 17, 15, 0, tzinfo=TZ)
            check("24/12 er aflyst -> spring over",
                  await mod.cancelled_poll_bar_date(torsdag_24) == date(2026, 12, 24))
            check("afstemning tirsdag 29/12 handler om aflyste 31/12",
                  await mod.cancelled_poll_bar_date(tirsdag_29) == date(2026, 12, 31))
            check("17/12 er ikke aflyst -> send som normalt",
                  await mod.cancelled_poll_bar_date(torsdag_17) is None)
        finally:
            M.discord.TextChannel = orig
            db.close()


async def main():
    test_all_submodules_eagerly_imported()
    test_king_and_marathon()
    test_king_with_company_rule()
    test_waiting_for_players()
    test_early_bird_and_closer()
    test_early_bird_alone_before_opening()
    test_early_bird_shared_by_everyone()
    test_kept_promise()
    test_surprise()
    test_speedrun()
    test_big_words_and_slow_starter()
    test_empty_and_cancelled()
    test_embed_omits_empty()
    test_tally_and_badges()
    test_promise_window()
    test_poll_bar_date()
    test_set_total_correction()
    await test_year_periods()
    await test_late_notices()
    await test_vote_sync()
    await test_quotes_and_profile()
    await test_year_review()
    print("\nALLE AWARDS-TESTS BESTÅET ✅")


if __name__ == "__main__":
    asyncio.run(main())
