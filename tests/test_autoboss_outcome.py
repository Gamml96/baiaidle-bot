"""Testes da detecção de vitória/derrota do AutoBoss.

Cobrem o fallback usado quando a bossbar desaparece: classificação do banner,
leitura do HP da party e a decisão final conservadora.
"""

import unittest
from unittest.mock import AsyncMock, patch

from baiaidle import autoboss


class TestParseHpPair(unittest.TestCase):
    def test_parses_dotted_values(self):
        self.assertEqual(autoboss._parse_hp_pair("10.347/10.391"), (10347, 10391))

    def test_parses_zero(self):
        self.assertEqual(autoboss._parse_hp_pair("0/10.391"), (0, 10391))

    def test_returns_none_without_slash(self):
        self.assertIsNone(autoboss._parse_hp_pair("100%"))

    def test_returns_none_for_empty(self):
        self.assertIsNone(autoboss._parse_hp_pair(""))
        self.assertIsNone(autoboss._parse_hp_pair(None))


class TestClassifyBanner(unittest.TestCase):
    def test_victory_banner(self):
        self.assertTrue(
            autoboss._classify_banner("Infernal Demon derrotado!", "Infernal Demon")
        )

    def test_victory_verb_banner(self):
        self.assertTrue(
            autoboss._classify_banner("Você derrotou Infernal Demon", "Infernal Demon")
        )

    def test_defeat_banner_takes_priority(self):
        # Frase contém o nome do boss E "derrotado", mas é derrota.
        self.assertFalse(
            autoboss._classify_banner(
                "Você foi derrotado por Infernal Demon", "Infernal Demon"
            )
        )

    def test_boss_defeated_party_is_defeat(self):
        self.assertFalse(
            autoboss._classify_banner(
                "Infernal Demon derrotou a party", "Infernal Demon"
            )
        )

    def test_unrelated_banner_is_undefined(self):
        self.assertIsNone(autoboss._classify_banner("Bem-vindo à cidade", "Infernal Demon"))

    def test_empty_banner_is_undefined(self):
        self.assertIsNone(autoboss._classify_banner("", "Infernal Demon"))


class TestDetectFightOutcome(unittest.IsolatedAsyncioTestCase):
    def _patch(self, banner_text, summary):
        return (
            patch.object(
                autoboss,
                "get_banner",
                AsyncMock(return_value={"found": True, "text": banner_text}),
            ),
            patch.object(
                autoboss,
                "get_party_hp_summary",
                AsyncMock(return_value=summary),
            ),
        )

    async def _detect(self, banner_text, summary):
        p_banner, p_summary = self._patch(banner_text, summary)
        with p_banner, p_summary:
            return await autoboss._detect_fight_outcome(
                object(), "Infernal Demon", banner_timeout=0
            )

    async def test_banner_victory_wins(self):
        self.assertTrue(
            await self._detect(
                "Infernal Demon derrotado!",
                {"members": 3, "dead": 3, "alive": 0, "all_dead": True},
            )
        )

    async def test_banner_defeat_loses(self):
        self.assertFalse(
            await self._detect(
                "Você foi derrotado por Infernal Demon",
                {"members": 3, "dead": 0, "alive": 3, "all_dead": False},
            )
        )

    async def test_no_banner_all_party_dead_is_defeat(self):
        self.assertFalse(
            await self._detect(
                "",
                {"members": 3, "dead": 3, "alive": 0, "all_dead": True},
            )
        )

    async def test_no_banner_party_alive_is_victory(self):
        self.assertTrue(
            await self._detect(
                "",
                {"members": 3, "dead": 1, "alive": 2, "all_dead": False},
            )
        )

    async def test_no_banner_no_party_data_is_conservative_defeat(self):
        self.assertFalse(
            await self._detect(
                "",
                {"members": 0, "dead": 0, "alive": 0, "all_dead": False},
            )
        )


if __name__ == "__main__":
    unittest.main()
