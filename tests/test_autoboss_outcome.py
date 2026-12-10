"""Testes da detecção de vitória/derrota do AutoBoss.

Cobrem o fallback usado quando a bossbar desaparece: classificação do banner,
leitura do HP da party e a decisão final conservadora.
"""

import json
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


class TestClassifyNotifications(unittest.TestCase):
    def test_boss_defeated_notification_is_victory(self):
        outcome, evidence = autoboss._classify_notifications(
            [
                "Pó da Forja no limite (4500/4500): 7 descartado.",
                "Exp acumulada entregue: 449.763 (boss derrotado).",
                "Boss derrotado!",
                "Anomaly derrotado!",
            ],
            "Anomaly",
        )
        self.assertTrue(outcome)
        self.assertIn("Anomaly derrotado!", evidence)

    def test_you_were_defeated_by_boss_is_defeat(self):
        # Contem "derrotado", mas quem perdeu foi a party.
        outcome, evidence = autoboss._classify_notifications(
            ["Você foi derrotado por Anomaly"], "Anomaly"
        )
        self.assertFalse(outcome)
        self.assertIn("Você foi derrotado por Anomaly", evidence)

    def test_you_were_defeated_by_boss_with_exclamation(self):
        outcome, _ = autoboss._classify_notifications(
            ["Você foi derrotado por Anomaly!"], "Anomaly"
        )
        self.assertFalse(outcome)

    def test_boss_defeated_is_victory(self):
        outcome, evidence = autoboss._classify_notifications(
            ["Anomaly derrotado!"], "Anomaly"
        )
        self.assertTrue(outcome)
        self.assertEqual(evidence, "Anomaly derrotado!")

    def test_exp_delivered_boss_defeated_is_victory(self):
        outcome, _ = autoboss._classify_notifications(
            ["Exp acumulada entregue: 449.763 (boss derrotado)."], "Anomaly"
        )
        self.assertTrue(outcome)

    def test_wipe_then_boss_kill_is_victory(self):
        # A party morreu numa wave, mas o boss caiu na sequencia.
        outcome, evidence = autoboss._classify_notifications(
            [
                "Party dizimada! Reiniciando a wave 1…",
                "Boss derrotado!",
                "Anomaly derrotado!",
            ],
            "Anomaly",
        )
        self.assertTrue(outcome)
        self.assertIn("Anomaly derrotado!", evidence)

    def test_only_wipe_is_defeat(self):
        outcome, evidence = autoboss._classify_notifications(
            ["Party dizimada! Voltando para a cidade…"], "Anomaly"
        )
        self.assertFalse(outcome)
        self.assertIn("dizimada", evidence)

    def test_generic_boss_defeated_without_name(self):
        outcome, _ = autoboss._classify_notifications(["Boss derrotado!"], "Anomaly")
        self.assertTrue(outcome)

    def test_wave_notifications_are_ignored(self):
        outcome, _ = autoboss._classify_notifications(
            ["Wave 5/10 concluída!", "Vexclaw concluída!"],
            "Vexclaw",
        )
        self.assertIsNone(outcome)

    def test_defeat_notification_beats_kill_word(self):
        outcome, evidence = autoboss._classify_notifications(
            ["Anomaly derrotou a party", "Party dizimada! Voltando para a cidade…"],
            "Anomaly",
        )
        self.assertFalse(outcome)
        self.assertIn("derrotou a party", evidence)

    def test_unrelated_notifications_are_undefined(self):
        outcome, _ = autoboss._classify_notifications(
            ["golden sickle Épico dropou!", "Vendidos 96 itens por 1069900g."],
            "Anomaly",
        )
        self.assertIsNone(outcome)


class TestNotificationRecorder(unittest.IsolatedAsyncioTestCase):
    async def test_installs_and_reads(self):
        class FakeTab:
            def __init__(self):
                self.scripts = []

            async def execute_script(self, script):
                self.scripts.append(script)
                return {
                    "result": {
                        "result": {
                            "value": json.dumps(
                                {
                                    "installed": True,
                                    "notifications": [
                                        {"kind": "log", "text": "Boss derrotado!"},
                                        {"kind": "banner", "text": "Anomaly derrotado!"},
                                    ],
                                    "banners": [],
                                    "toasts": [],
                                }
                            )
                        }
                    }
                }

        tab = FakeTab()
        self.assertTrue(await autoboss.install_notification_recorder(tab))
        self.assertTrue(any("MutationObserver" in s for s in tab.scripts))

        texts = await autoboss.get_game_notifications(tab)
        self.assertEqual(texts, ["Boss derrotado!", "Anomaly derrotado!"])

        await autoboss.reset_notification_recorder(tab)
        self.assertTrue(any("__bbNotifs.length = 0" in s for s in tab.scripts))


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

    async def test_notification_victory_decides_without_party_data(self):
        with patch.object(
            autoboss, "get_party_hp_summary", AsyncMock(return_value={"members": 0})
        ), patch.object(
            autoboss, "get_game_notifications", AsyncMock(return_value=[])
        ), patch.object(
            autoboss, "get_banner", AsyncMock(return_value={"found": True, "text": ""})
        ):
            self.assertTrue(
                await autoboss._detect_fight_outcome(
                    object(),
                    "Anomaly",
                    banner_timeout=0,
                    notifications=["Boss derrotado!", "Anomaly derrotado!"],
                )
            )

    async def test_notification_defeat_overrides_alive_party(self):
        with patch.object(
            autoboss,
            "get_party_hp_summary",
            AsyncMock(return_value={"members": 3, "dead": 0, "alive": 3, "all_dead": False}),
        ), patch.object(
            autoboss, "get_game_notifications", AsyncMock(return_value=[])
        ), patch.object(
            autoboss, "get_banner", AsyncMock(return_value={"found": True, "text": ""})
        ):
            self.assertFalse(
                await autoboss._detect_fight_outcome(
                    object(),
                    "Anomaly",
                    banner_timeout=0,
                    notifications=["Party dizimada! Voltando para a cidade…"],
                )
            )

    async def test_reads_notifications_from_page_when_none_passed(self):
        with patch.object(
            autoboss, "get_party_hp_summary", AsyncMock(return_value={"members": 0})
        ), patch.object(
            autoboss,
            "get_game_notifications",
            AsyncMock(return_value=["Anomaly derrotado!"]),
        ), patch.object(
            autoboss, "get_banner", AsyncMock(return_value={"found": True, "text": ""})
        ):
            self.assertTrue(
                await autoboss._detect_fight_outcome(
                    object(), "Anomaly", banner_timeout=0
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
