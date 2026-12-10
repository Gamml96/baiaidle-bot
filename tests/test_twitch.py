import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from baiaidle import twitch


class TestTwitchLoginExtraction(unittest.TestCase):
    def test_extract_from_thumbnail(self):
        src = "https://static-cdn.jtvnw.net/previews-ttv/live_user_SomeStreamer-320x180.jpg"
        self.assertEqual(twitch.extract_login_from_preview(src), "somestreamer")

    def test_extract_with_query_string(self):
        src = "https://static-cdn.jtvnw.net/previews-ttv/live_user_abc_123-560x315.jpg?t=123"
        self.assertEqual(twitch.extract_login_from_preview(src), "abc_123")

    def test_extract_ignores_non_preview_urls(self):
        self.assertIsNone(twitch.extract_login_from_preview(""))
        self.assertIsNone(twitch.extract_login_from_preview("https://example.com/a.jpg"))

    def test_extract_never_returns_generic_word(self):
        # O falso positivo antigo: a palavra "Twitch" de um texto qualquer.
        self.assertIsNone(twitch.extract_login_from_preview("Twitch"))


class TestPickLive(unittest.TestCase):
    def test_picks_first_active_live(self):
        lives = [
            {"login": "parceiro", "off": False, "afk": False, "partner": True},
            {"login": "outro", "off": False, "afk": False, "partner": False},
        ]
        self.assertEqual(twitch.pick_live(lives)["login"], "parceiro")

    def test_skips_drop_ended(self):
        lives = [
            {"login": "esgotada", "off": True, "afk": False},
            {"login": "valida", "off": False, "afk": False},
        ]
        self.assertEqual(twitch.pick_live(lives)["login"], "valida")

    def test_prefers_non_afk(self):
        lives = [
            {"login": "afk", "off": False, "afk": True},
            {"login": "ativa", "off": False, "afk": False},
        ]
        self.assertEqual(twitch.pick_live(lives)["login"], "ativa")

    def test_falls_back_to_afk_if_only_option(self):
        lives = [{"login": "afk", "off": False, "afk": True}]
        self.assertEqual(twitch.pick_live(lives)["login"], "afk")

    def test_returns_none_without_valid_lives(self):
        self.assertIsNone(twitch.pick_live([]))
        self.assertIsNone(twitch.pick_live([{"login": "x", "off": True}]))

    def test_requires_login(self):
        self.assertIsNone(twitch.pick_live([{"login": "", "off": False}]))

    def test_exclude_skips_current_channel(self):
        lives = [
            {"login": "atual", "off": False, "afk": False},
            {"login": "outra", "off": False, "afk": False},
        ]
        self.assertEqual(twitch.pick_live(lives, exclude="ATUAL")["login"], "outra")

    def test_exclude_returns_none_when_only_option(self):
        lives = [{"login": "atual", "off": False, "afk": False}]
        self.assertIsNone(twitch.pick_live(lives, exclude="atual"))


class TestNormalizeToken(unittest.TestCase):
    def test_strips_oauth_prefix(self):
        self.assertEqual(twitch.normalize_token("oauth:abc"), "abc")
        self.assertEqual(twitch.normalize_token("OAUTH:abc"), "abc")

    def test_keeps_plain_token(self):
        self.assertEqual(twitch.normalize_token(" abc "), "abc")


class TestValidateToken(unittest.TestCase):
    def test_empty_token(self):
        ok, msg = twitch.validate_token("")
        self.assertFalse(ok)
        self.assertIn("vazio", msg.lower())

    def test_invalid_token_returns_login(self):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"login": "minhaconta"}).encode()

        with patch("urllib.request.urlopen", return_value=FakeResponse()):
            ok, login = twitch.validate_token("oauth:abc")
        self.assertTrue(ok)
        self.assertEqual(login, "minhaconta")


class FakeTab:
    def __init__(self, value):
        self.value = value
        self.scripts = []

    async def execute_script(self, script):
        self.scripts.append(script)
        return {"result": {"result": {"value": self.value}}}


class TestTwitchStatusFormatting(unittest.TestCase):
    def test_counting_status(self):
        status = {
            "found": True,
            "state": "counting",
            "label": "Contando",
            "big": "Você está sendo contado na live de Foo",
            "notes": ["Visto no chat há 3 min. O chat é conferido de 5 em 5 min."],
            "today_big": "285 min assistidos hoje",
            "today_aside": "+50 hoje",
        }
        texto = twitch.format_twitch_status(status)
        self.assertIn("Contagem: Contando", texto)
        self.assertIn("live de Foo", texto)
        self.assertIn("Visto no chat há 3 min", texto)
        self.assertIn("285 min assistidos hoje", texto)
        self.assertTrue(twitch.status_is_counting(status))

    def test_starting_counts_as_ok(self):
        status = {"found": True, "state": "starting", "label": "Começando"}
        self.assertTrue(twitch.status_is_counting(status))
        self.assertIn("Começando", twitch.format_twitch_status(status))

    def test_problem_states_are_not_counting(self):
        for state in ("away", "never", "bot"):
            status = {"found": True, "state": state, "label": "Fora"}
            self.assertFalse(twitch.status_is_counting(status))

    def test_missing_panel(self):
        texto = twitch.format_twitch_status({"found": False})
        self.assertIn("não consegui ler", texto)
        self.assertFalse(twitch.status_is_counting({"found": False}))


class TestGetTwitchLives(unittest.IsolatedAsyncioTestCase):
    async def test_reads_tiles_payload(self):
        payload = {
            "found": True,
            "lives": [
                {"login": "canal", "name": "Canal", "title": "Baiak", "off": False,
                 "afk": False, "partner": True, "meta": "drop por mais 1 h"},
            ],
        }
        tab = FakeTab(json.dumps(payload))
        with patch.object(twitch, "open_twitch_modal", AsyncMock(return_value=True)), \
             patch.object(twitch, "close_twitch_modal", AsyncMock()) as close_mock:
            data = await twitch.get_twitch_lives(tab)

        self.assertTrue(data["found"])
        self.assertEqual(data["lives"][0]["login"], "canal")
        close_mock.assert_awaited_once()

    async def test_returns_empty_when_modal_does_not_open(self):
        tab = FakeTab("")
        with patch.object(twitch, "open_twitch_modal", AsyncMock(return_value=False)), \
             patch.object(twitch, "close_twitch_modal", AsyncMock()):
            data = await twitch.get_twitch_lives(tab)

        self.assertFalse(data["found"])
        self.assertEqual(data["lives"], [])

    async def test_choose_uses_best_live(self):
        payload = {
            "found": True,
            "lives": [
                {"login": "esgotada", "off": True, "afk": False},
                {"login": "valida", "off": False, "afk": False},
            ],
        }
        tab = FakeTab(json.dumps(payload))
        with patch.object(twitch, "open_twitch_modal", AsyncMock(return_value=True)), \
             patch.object(twitch, "close_twitch_modal", AsyncMock()):
            channel = await twitch.choose_twitch_live(tab)

        self.assertEqual(channel, "valida")


class TestTwitchShopFormatting(unittest.TestCase):
    def test_shop_with_offers(self):
        shop = {
            "found": True,
            "balance": "500",
            "balanceSub": "Ganhou no total: 2.100 · Gastou no total: 1.600",
            "offers": [
                {"name": "Boost de XP +50%", "meta": "1 h", "price": "50",
                 "limit": "hoje 0/3", "buy": "Comprar", "buyDisabled": False},
                {"name": "Boost de Dano +25%", "meta": "1 h", "price": "50",
                 "limit": "hoje 3/3", "buy": "Limite atingido", "buyDisabled": True},
            ],
            "notes": ["Itens comprados chegam na Caixa de Entrada."],
        }
        texto = twitch.format_twitch_shop(shop)
        self.assertIn("saldo: 500 Streaming Coin", texto)
        self.assertIn("Boost de XP +50% (1 h) — 50 SC · hoje 0/3", texto)
        self.assertIn("Limite atingido", texto)
        self.assertIn("Caixa de Entrada", texto)

    def test_empty_shop(self):
        texto = twitch.format_twitch_shop({"found": True, "empty": True, "offers": []})
        self.assertIn("vazia no momento", texto)

    def test_loading_shop(self):
        texto = twitch.format_twitch_shop({"found": True, "loading": True, "offers": []})
        self.assertIn("Ainda carregando", texto)

    def test_missing_shop(self):
        texto = twitch.format_twitch_shop({"found": False})
        self.assertIn("não consegui ler", texto)


class TestGetTwitchShop(unittest.IsolatedAsyncioTestCase):
    async def test_reads_shop_payload(self):
        payload = {
            "found": True,
            "balance": "500",
            "balanceSub": "",
            "offers": [
                {"name": "Boost de Loot +50%", "meta": "1 h", "price": "50",
                 "limit": "hoje 0/3", "buy": "Comprar", "buyDisabled": False},
            ],
            "notes": [],
            "empty": False,
            "loading": False,
        }
        tab = FakeTab(json.dumps(payload))
        with patch.object(twitch, "open_twitch_modal", AsyncMock(return_value=True)), \
             patch.object(twitch, "close_twitch_modal", AsyncMock()) as close_mock:
            data = await twitch.get_twitch_shop(tab)

        self.assertTrue(data["found"])
        self.assertEqual(data["balance"], "500")
        self.assertEqual(data["offers"][0]["name"], "Boost de Loot +50%")
        self.assertIn('data-tab="loja"', tab.scripts[0])
        close_mock.assert_awaited_once()

    async def test_returns_not_found_when_modal_does_not_open(self):
        tab = FakeTab("")
        with patch.object(twitch, "open_twitch_modal", AsyncMock(return_value=False)), \
             patch.object(twitch, "close_twitch_modal", AsyncMock()):
            data = await twitch.get_twitch_shop(tab)

        self.assertFalse(data["found"])


class TestOfferPurchaseState(unittest.TestCase):
    def test_available_offer(self):
        state = twitch.offer_purchase_state(
            {"price": "50", "limit": "hoje 0/3", "buy": "Comprar", "buyDisabled": False},
            450,
        )
        self.assertTrue(state["available"])
        self.assertEqual(state["reason"], "ok")

    def test_daily_limit_blocks(self):
        state = twitch.offer_purchase_state(
            {"price": "50", "limit": "hoje 3/3", "buy": "Limite atingido", "buyDisabled": True},
            450,
        )
        self.assertFalse(state["available"])
        self.assertEqual(state["reason"], "limit")

    def test_low_balance_blocks(self):
        state = twitch.offer_purchase_state(
            {"price": "50", "limit": "hoje 0/3", "buy": "Comprar", "buyDisabled": False},
            20,
        )
        self.assertFalse(state["available"])
        self.assertEqual(state["reason"], "insufficient")

    def test_disabled_for_balance_with_enough_balance_is_loading(self):
        # O jogo bloqueia o botao com "Saldo insuficiente" enquanto rl = 0.
        state = twitch.offer_purchase_state(
            {"price": "50", "limit": "hoje 0/3", "buy": "Saldo insuficiente", "buyDisabled": True},
            500,
        )
        self.assertTrue(state["available"])
        self.assertEqual(state["reason"], "loading")

    def test_dotted_balance_parses(self):
        state = twitch.offer_purchase_state(
            {"price": "1.500", "limit": "", "buy": "Comprar", "buyDisabled": False},
            "1.600",
        )
        self.assertTrue(state["available"])


class TestShopSettled(unittest.TestCase):
    def test_settled_when_buttons_are_free(self):
        self.assertTrue(twitch._shop_is_settled({
            "found": True,
            "balance": "500",
            "offers": [
                {"price": "50", "limit": "hoje 0/3", "buy": "Comprar", "buyDisabled": False},
            ],
        }))

    def test_not_settled_when_offer_blocked_without_balance(self):
        self.assertFalse(twitch._shop_is_settled({
            "found": True,
            "balance": "",
            "offers": [
                {"price": "50", "limit": "hoje 0/3", "buy": "Saldo insuficiente", "buyDisabled": True},
            ],
        }))

    def test_not_settled_when_blocked_by_balance_but_balance_pays(self):
        self.assertFalse(twitch._shop_is_settled({
            "found": True,
            "balance": "500",
            "offers": [
                {"price": "50", "limit": "hoje 0/3", "buy": "Saldo insuficiente", "buyDisabled": True},
            ],
        }))

    def test_limit_blocked_counts_as_settled(self):
        self.assertTrue(twitch._shop_is_settled({
            "found": True,
            "balance": "500",
            "offers": [
                {"price": "50", "limit": "hoje 3/3", "buy": "Limite atingido", "buyDisabled": True},
            ],
        }))

    def test_empty_shop_counts_as_settled(self):
        self.assertTrue(twitch._shop_is_settled({"found": True, "offers": [], "empty": True}))

    def test_get_twitch_shop_marks_stale_read(self):
        class BlockedTab:
            def __init__(self):
                self.calls = 0

            async def execute_script(self, script):
                self.calls += 1
                payload = {
                    "found": True,
                    "balance": "",
                    "offers": [
                        {"name": "Boost de XP +50%", "meta": "1 h", "price": "50",
                         "limit": "hoje 0/3", "buy": "Saldo insuficiente", "buyDisabled": True},
                    ],
                    "notes": [],
                    "empty": False,
                    "loading": False,
                }
                return {"result": {"result": {"value": json.dumps(payload)}}}

        tab = BlockedTab()
        with patch.object(twitch, "open_twitch_modal", AsyncMock(return_value=True)), \
             patch.object(twitch, "close_twitch_modal", AsyncMock()):
            data = asyncio.run(twitch.get_twitch_shop(tab, timeout=1.5))

        self.assertTrue(data["stale"])
        self.assertGreater(tab.calls, 1)


class TestTwitchPurchaseFormatting(unittest.TestCase):
    def test_success_result(self):
        texto = twitch.format_twitch_purchase_result({
            "ok": True,
            "name": "Boost de XP +50%",
            "balance": "450",
            "limit": "hoje 1/3",
            "note": "Boost de XP ativado!",
        })
        self.assertIn("Compra concluída", texto)
        self.assertIn("Boost de XP +50%", texto)
        self.assertIn("450 Streaming Coin", texto)
        self.assertIn("hoje 1/3", texto)
        self.assertIn("ativado", texto)

    def test_failure_result(self):
        texto = twitch.format_twitch_purchase_result({
            "ok": False,
            "reason": "unavailable",
            "buy": "Limite atingido",
            "notes": [{"text": "Você já comprou o máximo desta oferta hoje.", "bad": True}],
        })
        self.assertIn("NÃO realizada", texto)
        self.assertIn("Limite atingido", texto)
        self.assertIn("Você já comprou o máximo desta oferta hoje.", texto)

    def test_game_note_failure_result(self):
        texto = twitch.format_twitch_purchase_result({
            "ok": False,
            "reason": "game_note",
            "note": "Boost se compra numa caçada ou na cidade.",
            "shop_open": True,
        })
        self.assertIn("Boost se compra numa caçada", texto)
        self.assertIn("Deixei a janela da Twitch aberta", texto)

    def test_timeout_result_keeps_modal_hint(self):
        texto = twitch.format_twitch_purchase_result({
            "ok": False,
            "reason": "timeout",
            "maybe_completed": True,
            "shop_open": True,
        })
        self.assertIn("Confira a loja", texto)
        self.assertIn("Se o saldo mudou", texto)

    def test_timeout_result(self):
        texto = twitch.format_twitch_purchase_result(
            {"ok": False, "reason": "timeout", "maybe_completed": True}
        )
        self.assertIn("Confira a loja", texto)

    def test_empty_result(self):
        self.assertIn("não realizada", twitch.format_twitch_purchase_result(None))


class ScriptedShopTab:
    """Tab falsa que responde arm/confirm/leitura com dados diferentes."""

    def __init__(self, shop_after, arm=None):
        self.shop_after = shop_after
        self.arm = arm
        self.scripts = []

    async def execute_script(self, script):
        self.scripts.append(script)
        if "yes.click();" in script:
            value = {"ok": True, "clicked": True}
        elif "buyEl.click();" in script:
            value = self.arm or {
                "ok": True,
                "body": "Comprar Boost de XP +50% por 50 Streaming Coin?",
                "yesLabel": "Confirmar",
                "oldNote": "",
                "oldNoteOk": False,
                "oldNoteBad": False,
                "oldBalance": "500",
                "oldLimit": "hoje 0/3",
            }
        elif "bodyText.includes" in script:
            value = self.shop_after
        else:
            value = {}
        return {"result": {"result": {"value": json.dumps(value)}}}


def _shop(balance, limit):
    return {
        "found": True,
        "balance": balance,
        "balanceSub": "",
        "offers": [{
            "name": "Boost de XP +50%",
            "meta": "1 h",
            "price": "50",
            "limit": limit,
            "buy": "Comprar",
            "buyDisabled": False,
            "note": "",
            "noteOk": False,
            "noteBad": False,
        }],
        "notes": [],
        "empty": False,
        "loading": False,
    }


class TestClassifyPurchaseNotes(unittest.TestCase):
    def test_boost_activated_is_success(self):
        verdict, text = twitch.classify_purchase_notes([
            {"text": "Itens comprados com Streaming Coin ficam presos à sua conta.", "ok": False, "bad": False},
            {"text": "Ativado! Boost de XP +50%", "ok": True, "bad": False},
        ])
        self.assertTrue(verdict)
        self.assertEqual(text, "Ativado! Boost de XP +50%")

    def test_item_delivered_to_inbox_is_success(self):
        verdict, _ = twitch.classify_purchase_notes(
            [{"text": "Comprado! Chegou na sua Caixa de Entrada.", "ok": True, "bad": False}]
        )
        self.assertTrue(verdict)

    def test_static_shop_notes_are_ignored(self):
        verdict, _ = twitch.classify_purchase_notes([
            {"text": "Itens comprados com Streaming Coin ficam presos à sua conta e chegam na Caixa de Entrada."},
            {"text": "Boost ativa na hora da compra — compre numa caçada ou na cidade."},
        ])
        self.assertIsNone(verdict)

    def test_recusal_is_failure(self):
        verdict, text = twitch.classify_purchase_notes([
            {"text": "Boost se compra numa caçada ou na cidade.", "ok": False, "bad": True},
        ])
        self.assertFalse(verdict)
        self.assertIn("caçada", text)

    def test_insufficient_balance_is_failure(self):
        verdict, _ = twitch.classify_purchase_notes(["Streaming Coins insuficientes."])
        self.assertFalse(verdict)

    def test_daily_limit_is_failure(self):
        verdict, _ = twitch.classify_purchase_notes(
            ["Você já comprou o máximo desta oferta hoje."]
        )
        self.assertFalse(verdict)

    def test_other_session_is_failure(self):
        verdict, _ = twitch.classify_purchase_notes(
            ["Outra sessão está usando esta conta."]
        )
        self.assertFalse(verdict)


class TestBuyTwitchOffer(unittest.IsolatedAsyncioTestCase):
    async def test_buys_and_detects_balance_change(self):
        tab = ScriptedShopTab(_shop("450", "hoje 1/3"))
        with patch.object(twitch, "open_twitch_modal", AsyncMock(return_value=True)), \
             patch.object(twitch, "close_twitch_modal", AsyncMock()) as close_mock:
            result = await twitch.buy_twitch_offer(tab, "Boost de XP +50%", "50")

        self.assertTrue(result["ok"])
        self.assertEqual(result["balance"], "450")
        self.assertTrue(any("yes.click();" in s for s in tab.scripts))
        close_mock.assert_awaited_once()

    async def test_aborts_when_price_changed(self):
        tab = ScriptedShopTab(
            _shop("500", "hoje 0/3"),
            arm={"ok": False, "reason": "price_changed", "price": "80"},
        )
        with patch.object(twitch, "open_twitch_modal", AsyncMock(return_value=True)), \
             patch.object(twitch, "close_twitch_modal", AsyncMock()):
            result = await twitch.buy_twitch_offer(tab, "Boost de XP +50%", "50")

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "price_changed")
        self.assertFalse(any("yes.click();" in s for s in tab.scripts))

    async def test_no_modal_means_no_purchase(self):
        tab = ScriptedShopTab(_shop("500", "hoje 0/3"))
        with patch.object(twitch, "open_twitch_modal", AsyncMock(return_value=False)), \
             patch.object(twitch, "close_twitch_modal", AsyncMock()):
            result = await twitch.buy_twitch_offer(tab, "Boost de XP +50%", "50")

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "modal")
        self.assertEqual(tab.scripts, [])


class NotesTab(ScriptedShopTab):
    """Tab falsa que tambem responde ao gravador de avisos da loja."""

    def __init__(self, shop_after, notes):
        super().__init__(shop_after)
        self.notes = notes

    async def execute_script(self, script):
        if "__twNotes" in script:
            return {
                "result": {
                    "result": {
                        "value": json.dumps(
                            {"installed": True, "notes": self.notes, "live": self.notes}
                        )
                    }
                }
            }
        return await super().execute_script(script)


class TestBuyTwitchOfferNotes(unittest.IsolatedAsyncioTestCase):
    async def test_boost_activated_note_is_success(self):
        tab = NotesTab(
            _shop("500", "hoje 1/3"),
            [{"text": "Ativado! Boost de XP +50%", "ok": True, "bad": False, "kind": "note"}],
        )
        with patch.object(twitch, "open_twitch_modal", AsyncMock(return_value=True)), \
             patch.object(twitch, "close_twitch_modal", AsyncMock()) as close_mock:
            result = await twitch.buy_twitch_offer(tab, "Boost de XP +50%", "50", timeout=3)

        self.assertTrue(result["ok"])
        self.assertIn("Ativado!", result["note"])
        close_mock.assert_awaited_once()

    async def test_refused_boost_keeps_modal_open(self):
        tab = NotesTab(
            _shop("500", "hoje 0/3"),
            [{"text": "Boost se compra numa caçada ou na cidade.", "ok": False, "bad": True, "kind": "note"}],
        )
        with patch.object(twitch, "open_twitch_modal", AsyncMock(return_value=True)), \
             patch.object(twitch, "close_twitch_modal", AsyncMock()) as close_mock:
            result = await twitch.buy_twitch_offer(tab, "Boost de XP +50%", "50", timeout=3)

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "game_note")
        self.assertIn("caçada", result["note"])
        close_mock.assert_not_awaited()

        texto = twitch.format_twitch_purchase_result(result)
        self.assertIn("Boost se compra numa caçada", texto)

    async def test_no_note_no_change_reports_timeout(self):
        tab = NotesTab(_shop("500", "hoje 0/3"), [])
        with patch.object(twitch, "open_twitch_modal", AsyncMock(return_value=True)), \
             patch.object(twitch, "close_twitch_modal", AsyncMock()):
            result = await twitch.buy_twitch_offer(tab, "Boost de XP +50%", "50", timeout=1)

        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "timeout")


if __name__ == "__main__":
    unittest.main()
