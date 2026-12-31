"""Controle de acesso do Telegram: fail-closed e decorators em todos os handlers.

Regressões cobertas:
- Sem TELEGRAM_ALLOWED_USER_ID, ninguém é autorizado (antes: todo mundo era).
- /ruinas e /arena não tinham @authorized_only.
- Todo CommandHandler registrado precisa apontar para método com
  @authorized_only (guarda contra esquecimento ao adicionar comando novo).
"""

import ast
import asyncio
import re
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import baiaidle.telegram_bot as telegram_bot
from baiaidle.telegram_bot import TelegramController

SOURCE = Path(__file__).resolve().parents[1] / "src" / "baiaidle" / "telegram_bot.py"
OWNER_ID = 123456789


def _controller():
    controller = object.__new__(TelegramController)
    controller.bot = MagicMock()
    controller.chat_id = None
    controller.action_lock = asyncio.Lock()
    return controller


def _update(user_id=OWNER_ID, callback=False):
    update = MagicMock()
    update.effective_user = MagicMock(id=user_id) if user_id is not None else None
    update.effective_chat = MagicMock(id=999)
    update.message = AsyncMock()
    update.callback_query = AsyncMock() if callback else None
    return update


class TestAuthorized(unittest.TestCase):
    def test_sem_id_configurado_ninguem_e_autorizado(self):
        controller = _controller()
        with patch.object(telegram_bot, "TELEGRAM_ALLOWED_USER_ID", None):
            self.assertFalse(controller.authorized(_update(OWNER_ID)))
            self.assertFalse(controller.authorized(_update(42)))

    def test_somente_o_dono_e_autorizado(self):
        controller = _controller()
        with patch.object(telegram_bot, "TELEGRAM_ALLOWED_USER_ID", OWNER_ID):
            self.assertTrue(controller.authorized(_update(OWNER_ID)))
            self.assertFalse(controller.authorized(_update(42)))
            self.assertFalse(controller.authorized(_update(None)))


class TestReject(unittest.IsolatedAsyncioTestCase):
    async def test_reject_sem_id_mostra_o_id_para_configurar(self):
        controller = _controller()
        update = _update(OWNER_ID)
        with patch.object(telegram_bot, "TELEGRAM_ALLOWED_USER_ID", None):
            await controller.reject(update)
        msg = update.message.reply_text.call_args[0][0]
        self.assertIn(str(OWNER_ID), msg)
        self.assertIn("TELEGRAM_ALLOWED_USER_ID", msg)

    async def test_reject_usuario_estranho_nao_vaza_id_do_dono(self):
        controller = _controller()
        update = _update(42)
        with patch.object(telegram_bot, "TELEGRAM_ALLOWED_USER_ID", OWNER_ID):
            await controller.reject(update)
        msg = update.message.reply_text.call_args[0][0]
        self.assertIn("não tem autorização", msg)
        self.assertNotIn(str(OWNER_ID), msg)


class TestHandlersProtegidos(unittest.IsolatedAsyncioTestCase):
    async def test_ruinas_e_arena_recusam_estranho_sem_tocar_no_jogo(self):
        controller = _controller()
        with patch.object(telegram_bot, "TELEGRAM_ALLOWED_USER_ID", OWNER_ID):
            for handler in (controller.ruinas, controller.arena):
                update = _update(42)
                await handler(update, MagicMock())
                update.message.reply_text.assert_awaited_once()
                self.assertIn(
                    "não tem autorização",
                    update.message.reply_text.call_args[0][0],
                )
        # Nenhum acesso à aba do jogo e chat_id não foi sequestrado.
        self.assertIsNone(controller.chat_id)

    def test_todo_command_handler_tem_authorized_only(self):
        source = SOURCE.read_text(encoding="utf-8")
        tree = ast.parse(source)
        methods = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == "TelegramController":
                for func in node.body:
                    if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        methods[func.name] = {
                            ast.unparse(d) for d in func.decorator_list
                        }

        handlers = re.findall(
            r'CommandHandler\("(\w+)", controller\.(\w+)\)', source
        )
        self.assertGreater(len(handlers), 40)
        for command, method in handlers:
            self.assertIn(
                "authorized_only",
                methods.get(method, set()),
                f"/{command} -> {method} sem @authorized_only",
            )

        # Callback de botões e roteador de texto também são protegidos.
        self.assertIn("authorized_only", methods["inline_button_handler"])
        self.assertIn("authorized_only", methods["text_menu_router"])


if __name__ == "__main__":
    unittest.main()
