import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from baiaidle.ruinas import (
    normalize_ruinas_tier,
    ruinas_tier_label,
    ruinas_tier_from_level,
    parse_frac,
    parse_ruinas_cost,
    parse_ruinas_level_req,
    format_pity_bar,
    recommend_ruinas_card,
    parse_ruinas_callback,
    _decorate_ruinas_card,
    open_ruinas_menu,
    read_ruinas_overview,
    read_ruinas_cards,
)


def _res(value):
    return {"result": {"result": {"value": value}}}


class TestRuinasParsers(unittest.TestCase):

    def test_normalize_ruinas_tier(self):
        self.assertEqual(normalize_ruinas_tier("Fácil"), "facil")
        self.assertEqual(normalize_ruinas_tier("Médio"), "medio")
        self.assertEqual(normalize_ruinas_tier("Difícil"), "dificil")
        self.assertEqual(normalize_ruinas_tier("dificil"), "dificil")
        self.assertEqual(normalize_ruinas_tier(1), "facil")
        self.assertEqual(normalize_ruinas_tier(4), "medio")
        self.assertEqual(normalize_ruinas_tier(7), "dificil")
        self.assertEqual(normalize_ruinas_tier(None), "facil")
        self.assertEqual(ruinas_tier_label("medio"), "Médio")

    def test_ruinas_tier_from_level(self):
        self.assertEqual(ruinas_tier_from_level(120), "facil")
        self.assertEqual(ruinas_tier_from_level(200), "facil")
        self.assertEqual(ruinas_tier_from_level(250), "medio")
        self.assertEqual(ruinas_tier_from_level(350), "medio")
        self.assertEqual(ruinas_tier_from_level(550), "dificil")
        self.assertEqual(ruinas_tier_from_level(None), "facil")

    def test_parse_frac(self):
        self.assertEqual(parse_frac("10/36"), (10, 36))
        self.assertEqual(parse_frac("2 / 36"), (2, 36))
        self.assertEqual(parse_frac("91/720"), (91, 720))
        self.assertEqual(parse_frac("sem garantia"), (None, None))
        self.assertEqual(parse_frac(""), (None, None))

    def test_parse_ruinas_cost(self):
        self.assertEqual(parse_ruinas_cost("40 de energia · 1 rolagem"), 40)
        self.assertEqual(parse_ruinas_cost("80 de energia · 2 rolagens · conta 2 na garantia"), 80)
        self.assertEqual(parse_ruinas_cost("1 rolagem"), None)

    def test_parse_ruinas_level_req(self):
        self.assertEqual(parse_ruinas_level_req("Nível 400+"), 400)
        self.assertEqual(parse_ruinas_level_req("Limpe a anterior"), None)

    def test_format_pity_bar(self):
        self.assertEqual(format_pity_bar(10, 36), "[███░░░░░░░] 28%")
        self.assertEqual(format_pity_bar(0, 20), "[░░░░░░░░░░] 0%")
        self.assertEqual(format_pity_bar(None, None), "[░░░░░░░░░░] 0%")


class TestRuinasCards(unittest.TestCase):

    def _raw(self, **over):
        base = {
            "id": "masmorra-4b", "nome": "Pântano das Almas Primais",
            "status_chips": [{"cls": "ms-chip ok", "texto": "Degrau limpo"}],
            "chefe": "Chefe Goshnar's Megalomania", "req_txt": "Nível 400+", "req_tip": "",
            "pity_txt": "10/36", "pity_tip": "A cada 36 prêmios...",
            "drops": [{"item": "soulmantle", "tip": ""}],
            "btn_txt": "Entrar", "btn_disabled": False, "btn_travado": False,
            "is_prox": False, "is_locked": False,
        }
        base.update(over)
        return base

    def test_decorate_available_card(self):
        c = _decorate_ruinas_card(self._raw())
        self.assertEqual(c["id"], "masmorra-4b")
        self.assertEqual(c["chefe"], "Goshnar's Megalomania")
        self.assertEqual(c["nivel_minimo"], 400)
        self.assertEqual(c["pity_atual"], 10)
        self.assertEqual(c["pity_max"], 36)
        self.assertEqual(c["pity_faltam"], 26)
        self.assertTrue(c["is_available"])
        self.assertTrue(c["status"].startswith("available"))

    def test_decorate_locked_card(self):
        c = _decorate_ruinas_card(self._raw(is_locked=True, btn_txt="", btn_disabled=None))
        self.assertEqual(c["status"], "locked")
        self.assertFalse(c["is_available"])

    def test_decorate_pending_pity_card(self):
        c = _decorate_ruinas_card(self._raw(btn_travado=True))
        self.assertEqual(c["status"], "pity_pending")
        self.assertFalse(c["is_available"])

    def test_decorate_prox_card(self):
        c = _decorate_ruinas_card(self._raw(is_prox=True))
        self.assertTrue(c["is_prox"])
        self.assertTrue(c["status"].startswith("próxima"))

    def test_recommend_picks_closest_to_guarantee(self):
        cards = [
            _decorate_ruinas_card(self._raw(id="masmorra-4", pity_txt="2/36")),
            _decorate_ruinas_card(self._raw(id="masmorra-4b", pity_txt="10/36")),
            _decorate_ruinas_card(self._raw(id="masmorra-5", pity_txt="0/40", is_locked=True, btn_txt="")),
        ]
        rec = recommend_ruinas_card(cards)
        self.assertEqual(rec["id"], "masmorra-4b")

    def test_recommend_empty(self):
        self.assertIsNone(recommend_ruinas_card([]))

    def test_parse_ruinas_callback_enter(self):
        # data-id usa hífen; o tier vem após o único underline
        self.assertEqual(parse_ruinas_callback("ruinas_enter_masmorra-4_dificil", "ruinas_enter_"), ("masmorra-4", "dificil"))
        self.assertEqual(parse_ruinas_callback("ruinas_enter_masmorra-4b_facil", "ruinas_enter_"), ("masmorra-4b", "facil"))

    def test_parse_ruinas_callback_confirm_mult(self):
        self.assertEqual(parse_ruinas_callback("ruinas_confirm_mult_masmorra-4b_medio", "ruinas_confirm_mult_"), ("masmorra-4b", "medio"))

    def test_parse_ruinas_callback_without_tier(self):
        self.assertEqual(parse_ruinas_callback("ruinas_card_masmorra-4b", "ruinas_card_"), ("masmorra-4b", "dificil"))


class TestRuinasNavigation(unittest.IsolatedAsyncioTestCase):

    async def test_open_ruinas_menu_opens_modal(self):
        tab = MagicMock()
        calls = [
            # click teleport-menu button: menu already open -> clicked masmorras
            _res(json.dumps({"clicked": "masmorras"})),
            # modal visible check -> visible
            _res(True),
        ]
        idx = 0

        async def mock_exec(js):
            nonlocal idx
            if idx < len(calls):
                r = calls[idx]; idx += 1; return r
            return _res(True)

        tab.execute_script = AsyncMock(side_effect=mock_exec)
        with patch("baiaidle.ruinas.ensure_hunt_menus_closed", new_callable=AsyncMock):
            self.assertTrue(await open_ruinas_menu(tab, timeout=2.0))

    async def test_open_ruinas_menu_timeout(self):
        tab = MagicMock()
        # 1. checagem inicial de visibilidade -> fechado
        # 2. click no menu de teleportes -> só abriu o menu, não o modal
        # 3..n. checagens de visibilidade no polling -> sempre fechado
        tab.execute_script = AsyncMock(return_value=_res(False))
        with patch("baiaidle.ruinas.ensure_hunt_menus_closed", new_callable=AsyncMock):
            self.assertFalse(await open_ruinas_menu(tab, timeout=0.4))
        # Chamou o botão de masmorras como fallback e depois fez o polling.
        self.assertGreaterEqual(tab.execute_script.await_count, 3)

    async def test_read_ruinas_overview(self):
        payload = {
            "ok": True, "premio_big": "2 runs com prêmio",
            "energia_sub": "91/720 de energia · enche 10 por hora",
            "energia_saldo": "91/720", "rolls_info": "40 de energia · 1 rolagem",
            "rolls": [{"label": "1x", "on": True}, {"label": "2x", "on": False}],
            "abas": [{"label": "Difícil", "on": True}],
            "personagem": "Royal MS · Lv 1322", "personagens": [], "erro": "",
        }
        tab = MagicMock()
        tab.execute_script = AsyncMock(return_value=_res(json.dumps(payload)))
        ov = await read_ruinas_overview(tab)
        self.assertEqual(ov["energia_atual"], 91)
        self.assertEqual(ov["energia_max"], 720)
        self.assertEqual(ov["custo_atual"], 40)
        self.assertEqual(ov["mult_atual"], 1)

    async def test_read_ruinas_overview_mult_2x(self):
        payload = {
            "ok": True, "energia_saldo": "91/720",
            "rolls_info": "80 de energia · 2 rolagens",
            "rolls": [{"label": "1x", "on": False}, {"label": "2x", "on": True}],
            "abas": [], "personagens": [],
        }
        tab = MagicMock()
        tab.execute_script = AsyncMock(return_value=_res(json.dumps(payload)))
        ov = await read_ruinas_overview(tab)
        self.assertEqual(ov["mult_atual"], 2)
        self.assertEqual(ov["custo_atual"], 80)

    async def test_read_ruinas_cards_decorates(self):
        payload = {
            "ok": True,
            "cards": [{
                "id": "masmorra-4", "nome": "Santuário das Almas Primais",
                "status_chips": [{"cls": "ms-chip ok", "texto": "Degrau limpo"}],
                "chefe": "Chefe Goshnar's Megalomania", "req_txt": "Nível 400+", "req_tip": "",
                "pity_txt": "2/36", "pity_tip": "", "drops": [],
                "btn_txt": "Entrar", "btn_disabled": False, "btn_travado": False,
                "is_prox": False, "is_locked": False,
            }],
        }
        tab = MagicMock()
        tab.execute_script = AsyncMock(side_effect=[_res(True), _res(json.dumps(payload))])
        cards = await read_ruinas_cards(tab, "dificil")
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["id"], "masmorra-4")
        self.assertEqual(cards[0]["pity_faltam"], 34)
        self.assertTrue(cards[0]["is_available"])


if __name__ == "__main__":
    unittest.main()
