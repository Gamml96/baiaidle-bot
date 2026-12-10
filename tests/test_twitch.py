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


if __name__ == "__main__":
    unittest.main()
