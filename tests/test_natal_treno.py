import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from baiaidle.natal import (
    _drag_treno_cargo_item,
    _read_treno_cargo_dom,
    choose_best_treno_route,
    dispatch_best_treno_route,
    enrich_treno_route,
    format_treno_status,
    get_treno_status,
    load_optimal_treno_cargo,
    optimize_treno_cargo,
    parse_treno_cargo_item_text,
    parse_treno_duration_minutes,
    parse_treno_espirito,
)


def _res(value):
    return {"result": {"result": {"value": value}}}


# Textos como os exibidos na aba Trenó (7 renas, +70% de Espírito).
ROUTES_RAW = [
    {
        "name": "Rota curta",
        "text": "Rota curta 1 h 36 min Traz cerca de 20 de Espírito. Despachar",
        "can_dispatch": True,
        "button_text": "Despachar",
    },
    {
        "name": "Rota média",
        "text": "Rota média 3 h 12 min Traz cerca de 37 de Espírito. Despachar",
        "can_dispatch": True,
        "button_text": "Despachar",
    },
    {
        "name": "Rota longa",
        "text": "Rota longa 6 h 24 min Traz cerca de 65 de Espírito. Despachar",
        "can_dispatch": True,
        "button_text": "Despachar",
    },
]


def _treno_payload(routes=None, **extra):
    payload = {
        "ok": True,
        "renas": 7,
        "bonus_pct": 70,
        "routes": ROUTES_RAW if routes is None else routes,
        "expressa": {
            "text": "Entrega Expressa 1 voo por dia Até 21 de Espírito. Voar",
            "can_fly": True,
            "button_text": "Voar",
        },
        "repairs": [{"text": "Consertar (200)", "can_repair": False}],
        "can_collect": False,
        "collect_text": "",
        "progress_lines": [],
        "sleigh_ready": False,
    }
    payload.update(extra)
    return payload


def _tab_with_calls(calls):
    tab = MagicMock()
    idx = 0

    async def mock_exec(js):
        nonlocal idx
        r = calls[idx]
        idx += 1
        return r

    tab.execute_script = AsyncMock(side_effect=mock_exec)
    return tab


def _ensure_calls():
    # _ensure_seasonal_tab: modal já aberto, clica na aba, aba pronta.
    return [
        _res(True),
        _res(json.dumps({"ok": True})),
        _res(True),
    ]


class TestTrenoParsers(unittest.TestCase):
    def test_parse_duration(self):
        self.assertEqual(parse_treno_duration_minutes("1 h 36 min"), 96)
        self.assertEqual(parse_treno_duration_minutes("6 h 24 min"), 384)
        self.assertEqual(parse_treno_duration_minutes("45 min"), 45)
        self.assertEqual(parse_treno_duration_minutes("2h"), 120)
        self.assertIsNone(parse_treno_duration_minutes("1 voo por dia"))
        self.assertIsNone(parse_treno_duration_minutes(""))

    def test_parse_espirito(self):
        self.assertEqual(parse_treno_espirito("Traz cerca de 20 de Espírito."), 20.0)
        self.assertEqual(parse_treno_espirito("Até 21 de Espírito"), 21.0)
        self.assertIsNone(parse_treno_espirito("sem recompensa"))

    def test_enrich_route_efficiency(self):
        curta = enrich_treno_route(ROUTES_RAW[0])
        self.assertEqual(curta["key"], "curta")
        self.assertEqual(curta["minutes"], 96)
        self.assertEqual(curta["espirito"], 20.0)
        self.assertEqual(curta["espirito_per_hour"], 12.5)

        media = enrich_treno_route(ROUTES_RAW[1])
        self.assertEqual(media["key"], "media")
        self.assertAlmostEqual(media["espirito_per_hour"], 11.56, places=2)

        longa = enrich_treno_route(ROUTES_RAW[2])
        self.assertAlmostEqual(longa["espirito_per_hour"], 10.16, places=2)

    def test_choose_best_is_short_route(self):
        routes = [enrich_treno_route(r) for r in ROUTES_RAW]
        best = choose_best_treno_route(routes)
        self.assertEqual(best["key"], "curta")

    def test_choose_best_ignores_disabled(self):
        raw = [dict(r) for r in ROUTES_RAW]
        raw[0]["can_dispatch"] = False
        routes = [enrich_treno_route(r) for r in raw]
        self.assertEqual(choose_best_treno_route(routes)["key"], "media")

    def test_choose_best_none_when_nothing_ready(self):
        raw = [dict(r, can_dispatch=False) for r in ROUTES_RAW]
        routes = [enrich_treno_route(r) for r in raw]
        self.assertIsNone(choose_best_treno_route(routes))
        self.assertIsNone(choose_best_treno_route([]))


class TestTrenoStatus(unittest.IsolatedAsyncioTestCase):
    async def test_get_treno_status(self):
        calls = _ensure_calls() + [_res(json.dumps(_treno_payload()))]
        tab = _tab_with_calls(calls)
        with patch("baiaidle.natal.asyncio.sleep", new=AsyncMock()):
            data = await get_treno_status(tab, auto_open=True, close_after=False)
        self.assertTrue(data["ok"])
        self.assertEqual(data["renas"], 7)
        self.assertEqual(data["bonus_pct"], 70)
        self.assertTrue(data["can_dispatch"])
        self.assertEqual(data["best_route"]["key"], "curta")
        self.assertEqual(data["expressa"]["espirito"], 21.0)

    def test_format_marks_best_route(self):
        data = _treno_payload()
        data["routes"] = [enrich_treno_route(r) for r in ROUTES_RAW]
        data["best_route"] = choose_best_treno_route(data["routes"])
        data["expressa"]["espirito"] = 21.0
        text = format_treno_status(data)
        self.assertIn("Rota curta", text)
        self.assertIn("mais eficiente", text)
        self.assertIn("12,5 Espírito/h", text)
        self.assertIn("Entrega Expressa", text)


class TestTrenoDispatch(unittest.IsolatedAsyncioTestCase):
    async def test_dispatch_best_route_verified(self):
        after_routes = [dict(r, can_dispatch=False) for r in ROUTES_RAW]
        calls = (
            _ensure_calls()
            + [_res(json.dumps(_treno_payload()))]          # leitura antes
            + [_res(json.dumps({"ok": True}))]              # clique Despachar
            + [_res(json.dumps({"ok": False, "cargo_open": False}))]  # sem tela de carga
            + [_res(json.dumps(_treno_payload(after_routes)))]  # leitura depois
        )
        tab = _tab_with_calls(calls)
        with patch("baiaidle.natal.asyncio.sleep", new=AsyncMock()):
            res = await dispatch_best_treno_route(tab, close_after=False)
        self.assertTrue(res["ok"])
        self.assertTrue(res["verified"])
        self.assertEqual(res["dispatched"]["key"], "curta")
        self.assertIn("Rota curta", res["message"])

    async def test_dispatch_specific_route(self):
        after_routes = [dict(r, can_dispatch=False) for r in ROUTES_RAW]
        calls = (
            _ensure_calls()
            + [_res(json.dumps(_treno_payload()))]
            + [_res(json.dumps({"ok": True}))]
            + [_res(json.dumps({"ok": False, "cargo_open": False}))]
            + [_res(json.dumps(_treno_payload(after_routes)))]
        )
        tab = _tab_with_calls(calls)
        with patch("baiaidle.natal.asyncio.sleep", new=AsyncMock()):
            res = await dispatch_best_treno_route(tab, route_key="longa", close_after=False)
        self.assertTrue(res["ok"])
        self.assertEqual(res["dispatched"]["key"], "longa")

    async def test_dispatch_none_ready_does_not_click(self):
        routes = [dict(r, can_dispatch=False) for r in ROUTES_RAW]
        calls = _ensure_calls() + [
            _res(json.dumps(_treno_payload(
                routes,
                progress_lines=["O trenó volta em 2 h."],
            )))
        ]
        tab = _tab_with_calls(calls)
        with patch("baiaidle.natal.asyncio.sleep", new=AsyncMock()):
            res = await dispatch_best_treno_route(tab, close_after=False)
        self.assertFalse(res["ok"])
        self.assertIsNone(res["dispatched"])
        self.assertIn("já está em rota", res["message"])
        # Nenhuma chamada além de garantir a aba + ler o DOM (sem clique).
        self.assertEqual(tab.execute_script.call_count, len(calls))

    async def test_dispatch_collects_then_no_route(self):
        # Trenó voltou: recolhe (fecha o modal, reabre a aba) e, sem
        # rota pronta, avisa que recolheu em vez de despachar.
        routes = [dict(r, can_dispatch=False) for r in ROUTES_RAW]
        collect_payload = _treno_payload(
            routes, can_collect=True, collect_text="Recolher o trenó",
            returned_espirito=35.0,
        )
        calls = (
            _ensure_calls()
            + [_res(json.dumps(collect_payload))]   # leitura: pronto p/ recolher
            + _ensure_calls()                        # collect_treno garante a aba
            + [_res(json.dumps(collect_payload))]   # collect_treno relê
            + [_res(True)]                           # clique Recolher o trenó
            + _ensure_calls()                        # reabre Natal -> Trenó
            + [_res(json.dumps(_treno_payload(routes)))]  # depois de recolher
        )
        tab = _tab_with_calls(calls)
        with patch("baiaidle.natal.asyncio.sleep", new=AsyncMock()):
            res = await dispatch_best_treno_route(tab, close_after=False)
        self.assertTrue(res["collected"]["collected"])
        self.assertIsNone(res["dispatched"])
        self.assertIn("recolhido com 35 de Espírito", res["message"])

    async def test_dispatch_collects_and_dispatches(self):
        routes_off = [dict(r, can_dispatch=False) for r in ROUTES_RAW]
        collect_payload = _treno_payload(
            routes_off, can_collect=True, collect_text="Recolher o trenó",
            returned_espirito=35.0,
        )
        calls = (
            _ensure_calls()
            + [_res(json.dumps(collect_payload))]
            + _ensure_calls()
            + [_res(json.dumps(collect_payload))]
            + [_res(True)]
            + _ensure_calls()
            + [_res(json.dumps(_treno_payload()))]       # rotas disponíveis
            + [_res(json.dumps({"ok": True}))]           # clique Despachar rota
            + [_res(json.dumps({"ok": False, "cargo_open": False}))]
            + [_res(json.dumps(_treno_payload(routes_off)))]
        )
        tab = _tab_with_calls(calls)
        with patch("baiaidle.natal.asyncio.sleep", new=AsyncMock()):
            res = await dispatch_best_treno_route(tab, close_after=False)
        self.assertTrue(res["ok"])
        self.assertEqual(res["dispatched"]["key"], "curta")
        self.assertIn("recolhido com 35 de Espírito", res["message"])
        self.assertIn("Rota curta", res["message"])


# Presentes reais lidos em 24/12/2026 (cap 240 oz, melhor possível 48).
CARGO_ITEMS = [
    {"idx": 0, "uid": "0", "name": "uma pilha de presentes", "weight_oz": 120.0, "espirito": 20.0},
    {"idx": 1, "uid": "1", "name": "um pacote do correio", "weight_oz": 89.0, "espirito": 12.0},
    {"idx": 2, "uid": "2", "name": "um par de sapatinhos recheados", "weight_oz": 12.0, "espirito": 2.0},
    {"idx": 3, "uid": "3", "name": "um presente vermelho", "weight_oz": 13.0, "espirito": 4.0},
    {"idx": 4, "uid": "4", "name": "um saco de presentes", "weight_oz": 44.0, "espirito": 8.0},
    {"idx": 5, "uid": "5", "name": "um boneco do Noel", "weight_oz": 30.0, "espirito": 8.0},
    {"idx": 6, "uid": "6", "name": "um cartão de Natal", "weight_oz": 3.0, "espirito": 1.0},
    {"idx": 7, "uid": "7", "name": "um presente verde", "weight_oz": 8.0, "espirito": 4.0},
    {"idx": 8, "uid": "8", "name": "um presente azul", "weight_oz": 12.0, "espirito": 2.0},
    {"idx": 9, "uid": "9", "name": "uma bandeja de biscoitos", "weight_oz": 28.0, "espirito": 4.0},
    {"idx": 10, "uid": "10", "name": "um ramo de azevinho", "weight_oz": 23.0, "espirito": 2.0},
    {"idx": 11, "uid": "11", "name": "uma guirlanda", "weight_oz": 51.0, "espirito": 8.0},
]


class TestTrenoCargo(unittest.IsolatedAsyncioTestCase):
    def test_parse_cargo_tooltip(self):
        parsed = parse_treno_cargo_item_text(
            "Você vê um saco de presentes. Pesa 44,00 oz. Vale 8 de Espírito."
        )
        self.assertEqual(parsed["name"], "um saco de presentes")
        self.assertEqual(parsed["weight_oz"], 44.0)
        self.assertEqual(parsed["espirito"], 8.0)
        self.assertIsNone(parse_treno_cargo_item_text("sem tooltip"))

    def test_optimize_cargo_real_case(self):
        plan = optimize_treno_cargo([dict(it) for it in CARGO_ITEMS], 240.0)
        self.assertEqual(plan["total_espirito"], 48.0)
        self.assertEqual(plan["total_weight_oz"], 239.0)
        self.assertEqual(
            {it["idx"] for it in plan["chosen"]}, {0, 2, 3, 4, 5, 7, 8}
        )

    def test_optimize_cargo_respects_cap(self):
        plan = optimize_treno_cargo([dict(it) for it in CARGO_ITEMS], 50.0)
        self.assertLessEqual(plan["total_weight_oz"], 50.0)
        self.assertEqual(plan["total_espirito"], 14.0)

    async def test_load_optimal_drags_chosen_items(self):
        state = {"used": 0.0, "carga": 0.0}
        dragged = []

        async def fake_read(tab):
            return {
                "ok": True, "cargo_open": True, "cap_oz": 240.0,
                "used_oz": state["used"], "carga_espirito": state["carga"],
                "best_espirito": 48.0, "items": [dict(it) for it in CARGO_ITEMS],
                "dispatch_text": "Despachar (×2,4)",
            }

        async def fake_drag(tab, uid):
            dragged.append(int(uid))
            item = CARGO_ITEMS[int(uid)]
            state["used"] += item["weight_oz"]
            state["carga"] += item["espirito"]
            return True

        with patch("baiaidle.natal._read_treno_cargo_dom", side_effect=fake_read), \
             patch("baiaidle.natal._drag_treno_cargo_item", side_effect=fake_drag), \
             patch("baiaidle.natal.asyncio.sleep", new=AsyncMock()):
            res = await load_optimal_treno_cargo(MagicMock())
        self.assertTrue(res["ok"])
        self.assertEqual(set(dragged), {0, 2, 3, 4, 5, 7, 8})
        self.assertEqual(res["total_espirito"], 48.0)
        self.assertEqual(res["total_weight_oz"], 239.0)

    async def test_load_optimal_refuses_unread_items(self):
        items = [dict(it) for it in CARGO_ITEMS]
        items[0] = {"idx": 0, "uid": "0", "name": "uma pilha de presentes"}

        async def fake_read(tab):
            return {
                "ok": True, "cargo_open": True, "cap_oz": 240.0,
                "used_oz": 0.0, "carga_espirito": 0.0, "best_espirito": 48.0,
                "items": items,
            }

        with patch("baiaidle.natal._read_treno_cargo_dom", side_effect=fake_read), \
             patch("baiaidle.natal.asyncio.sleep", new=AsyncMock()):
            res = await load_optimal_treno_cargo(MagicMock())
        self.assertFalse(res["ok"])
        self.assertIn("arrumação automática", res["error"])


# Presentes reais de 24/12/2026 à noite (cap 210 oz, melhor possível
# 51): o ótimo deixa a pilha de presentes (103 oz) de fora.
CARGO_ITEMS_210 = [
    {"idx": 0, "uid": "0", "name": "um saco de presentes", "weight_oz": 38.0, "espirito": 9.0},
    {"idx": 1, "uid": "1", "name": "um ramo de azevinho", "weight_oz": 22.0, "espirito": 4.0},
    {"idx": 2, "uid": "2", "name": "um presente azul", "weight_oz": 15.0, "espirito": 4.0},
    {"idx": 3, "uid": "3", "name": "um cartão de Natal", "weight_oz": 3.0, "espirito": 1.0},
    {"idx": 4, "uid": "4", "name": "um boneco do Noel", "weight_oz": 26.0, "espirito": 7.0},
    {"idx": 5, "uid": "5", "name": "um pacote do correio", "weight_oz": 68.0, "espirito": 14.0},
    {"idx": 6, "uid": "6", "name": "uma bandeja de biscoitos", "weight_oz": 24.0, "espirito": 4.0},
    {"idx": 7, "uid": "7", "name": "um presente vermelho", "weight_oz": 14.0, "espirito": 4.0},
    {"idx": 8, "uid": "8", "name": "um par de sapatinhos recheados", "weight_oz": 10.0, "espirito": 4.0},
    {"idx": 9, "uid": "9", "name": "uma guirlanda", "weight_oz": 55.0, "espirito": 9.0},
    {"idx": 10, "uid": "10", "name": "um presente verde", "weight_oz": 8.0, "espirito": 4.0},
    {"idx": 11, "uid": "11", "name": "uma pilha de presentes", "weight_oz": 103.0, "espirito": 19.0},
]


class TestTrenoCargoRealDom(unittest.IsolatedAsyncioTestCase):
    def test_optimize_cargo_cap_210_real_case(self):
        plan = optimize_treno_cargo([dict(it) for it in CARGO_ITEMS_210], 210.0)
        self.assertEqual(plan["total_espirito"], 51.0)
        self.assertEqual(plan["total_weight_oz"], 204.0)
        self.assertEqual(
            {it["uid"] for it in plan["chosen"]},
            {"0", "1", "2", "3", "4", "5", "7", "8", "10"},
        )

    async def test_read_cargo_uses_real_selectors_and_tooltip(self):
        payload = {
            "ok": True, "cargo_open": True,
            "text": ("Carregar o trenó Rota curta: cerca de 20 de Espírito "
                     "antes da carga. Trenó Cap: 0,00 / 210,00 oz "
                     "Carga: 0 de Espírito (a melhor possível: 51) "
                     "Arrumação automática (×1,2) Despachar (×1,0)"),
            "items": [
                {"uid": "0", "name": "um saco de presentes",
                 "tooltip": "Você vê um saco de presentes. Pesa 38,00 oz. Vale 9 de Espírito."},
                {"uid": "11", "name": "uma pilha de presentes",
                 "tooltip": "Você vê uma pilha de presentes. Pesa 103,00 oz. Vale 19 de Espírito."},
            ],
            "dispatch_text": "Despachar (×1,0)",
            "dispatch_enabled": False,
        }
        seen_js = []

        async def fake_exec(js):
            seen_js.append(js)
            return _res(json.dumps(payload))

        tab = MagicMock()
        tab.execute_script = AsyncMock(side_effect=fake_exec)
        data = await _read_treno_cargo_dom(tab)
        self.assertEqual(data["cap_oz"], 210.0)
        self.assertEqual(data["used_oz"], 0.0)
        self.assertEqual(data["best_espirito"], 51.0)
        self.assertEqual(data["items"][0]["weight_oz"], 38.0)
        self.assertEqual(data["items"][0]["espirito"], 9.0)
        self.assertEqual(data["items"][1]["idx"], 11)
        js = seen_js[0]
        for needle in (".tc-card", "img.tc-item", ".tc-msg", "PointerEvent",
                       "pointerover", "aria-disabled"):
            self.assertIn(needle, js)

    async def test_drag_js_targets_item_not_document(self):
        seen_js = []

        async def fake_exec(js):
            seen_js.append(js)
            return _res(True)

        tab = MagicMock()
        tab.execute_script = AsyncMock(side_effect=fake_exec)
        self.assertTrue(await _drag_treno_cargo_item(tab, "10"))
        js = seen_js[0]
        for needle in ("img.tc-item", 'data-uid="', "img.tc-treno",
                       "pointerdown", "pointermove", "pointerup", "PointerEvent"):
            self.assertIn(needle, js)
        # Disparar no document quebra o handler do jogo (target.closest).
        self.assertNotIn("document.dispatchEvent", js)


if __name__ == "__main__":
    unittest.main()
