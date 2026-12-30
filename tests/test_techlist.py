"""The guide's list of every tech (/help#techs) leaves nothing out, and says what the game does."""
import re

import pytest

from expance_server import advanced as AD
from expance_server import ships as SH
from expance_server import sim as S
from expance_server import tech as T
from expance_server import techlist as TL
from expance_server.helptables import SECRET
from expance_server.ships import FRAMES, PARTS, PartId as P

PAGE = TL.techs()


def plain(html: str) -> str:
    return re.sub(r"<[^>]+>", " ", html)


@pytest.mark.parametrize("p", PARTS.values(), ids=lambda p: p.abbr)
def test_every_part_is_there_with_every_upgrade(p):
    assert PAGE.count(f'id="{TL.slug(p.name)}"') == 1 and f'href="#{TL.slug(p.name)}"' in PAGE
    e = TL.entry(p)
    rows = re.findall(r"<tr>(.*?)</tr>", e)[1:]
    assert [re.search(r"<strong>(.*?)</strong>", r)[1] for r in rows if "<strong>" in r.split("</td>")[0]] == \
        [T.STATS[s].name for s in p.tech.upgrades]
    for s, r in zip(p.tech.upgrades, rows):
        cells = [plain(c).strip() for c in re.findall(r"<td.*?>(.*?)</td>", r)]
        top = T.top_level(p.tech, s)
        assert len(cells) == 6
        if "no effect yet" not in cells[1]:
            real = cells[2:3 + top]
            assert len(set(real)) == top + 1 and "—" not in real, (p.name, cells)     # each level changes something
        assert cells[3 + top:] == ["—"] * (3 - top)
    if any(s not in T.POINT_STATS for s in p.tech.upgrades):
        for n in range(1, 3):
            assert f"{T.upgrade_cost(p.cost, n):,} cr" in e


def test_the_words_are_for_what_there_is_and_no_more():
    assert set(TL.WHAT) == set(PARTS)
    assert set(TL.UPGRADES) == set(T.STATS) == {s for p in PARTS.values() for s in p.tech.upgrades}
    assert {c for _, _, c in TL.GROUPS} == {p.cat for p in PARTS.values()}


def test_blueprints_come_from_who_carries_them():
    prints = {p for p in SH.BLUEPRINTS if p in PARTS}
    assert set(TL.PRINTS) == prints
    drops = {d: b.name for b in (*S.BOSSES, S.SHADE_BOSS, S.DYNAMO_BOSS, S.MAW_BOSS) for d in b.drops if d in PARTS}
    frames = {f.blueprint: f.name for f in FRAMES.values() if f.blueprint}
    assert set(drops) | set(frames) == prints
    for part, name in {**drops, **frames}.items():
        assert name.split()[-1] in TL.PRINTS[part], (PARTS[part].name, name)
    from expance_server.void import DROP_RING
    assert DROP_RING == {P.SLIPSTREAM: 2}


def test_what_is_bought_with_points_is_there_too():
    text = plain(PAGE)
    for b in AD.BRANCHES.values():
        assert b.name in text
    assert "Advanced starbases" in text and "Hardpoint kit" in text and "Supply discount" in text


def test_it_tells_no_secrets():
    text = plain(PAGE).lower()
    for i in SECRET:
        assert SH.ITEMS[i].name.lower() not in text
    assert "temporal" not in text and "time-shifter" not in text and "pacify" not in text


def test_every_link_on_the_page_leads_somewhere():
    from tests.test_web import get, site
    page = get(site(), "/help").body.decode()
    ids = re.findall(r'\bid="([^"]+)"', page)
    assert len(ids) == len(set(ids))
    assert not {h for h in re.findall(r'href="#([^"]+)"', page)} - set(ids) - {"top"}
