import asyncio
import json


def _extract_value(result):
    try:
        return result["result"]["result"].get("value")
    except (TypeError, KeyError, AttributeError):
        return result


def _parse_json(result):
    val = _extract_value(result)
    if isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:
            return None
    if isinstance(val, dict):
        return val
    return None


async def is_seasonal_available(tab) -> bool:
    """Verifica se o botão #tab-seasonal ou #seasonal-overlay está presente e visível."""
    if not tab:
        return False
    js = """
    (() => {
        const isVis = (el) => {
            if (!el || el.classList.contains('hidden')) return false;
            const r = el.getBoundingClientRect();
            const s = window.getComputedStyle(el);
            return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
        };
        return isVis(document.getElementById('tab-seasonal')) ||
            isVis(document.getElementById('seasonal-overlay'));
    })()
    """
    try:
        return bool(_extract_value(await tab.execute_script(js)))
    except Exception:
        return False


async def open_seasonal_modal(tab, timeout: float = 5.0) -> bool:
    """Abre #seasonal-modal clicando em #tab-seasonal (fallback: #seasonal-overlay)."""
    if not tab:
        return False
    js_open = """
    (() => {
        const m = document.getElementById('seasonal-modal');
        if (m && !m.classList.contains('hidden')) {
            return JSON.stringify({ ok: true, already_open: true });
        }
        const tabBtn = document.getElementById('tab-seasonal');
        if (tabBtn && !tabBtn.classList.contains('hidden')) {
            tabBtn.click();
            return JSON.stringify({ ok: true, via: 'tab-seasonal' });
        }
        const ov = document.querySelector('#seasonal-overlay .wbk-row')
            || document.getElementById('seasonal-overlay');
        if (ov && !ov.classList.contains('hidden')) {
            ov.click();
            return JSON.stringify({ ok: true, via: 'seasonal-overlay' });
        }
        return JSON.stringify({ ok: false, error: 'Evento sazonal não encontrado na tela.' });
    })()
    """
    try:
        res = _parse_json(await tab.execute_script(js_open))
    except Exception:
        return False
    if not res or not res.get("ok"):
        return False

    start = asyncio.get_running_loop().time()
    js_check = """
    (() => {
        const m = document.getElementById('seasonal-modal');
        if (!m || m.classList.contains('hidden')) return JSON.stringify({ open: false });
        const ready = !!m.querySelector('.set-navitem');
        return JSON.stringify({ open: true, ready });
    })()
    """
    while True:
        try:
            st = _parse_json(await tab.execute_script(js_check))
        except Exception:
            st = None
        if st and st.get("open") and st.get("ready"):
            return True
        if asyncio.get_running_loop().time() - start >= timeout:
            return bool(st and st.get("open"))
        await asyncio.sleep(0.25)


async def close_seasonal_modal(tab) -> bool:
    """Fecha #seasonal-modal se estiver aberto."""
    if not tab:
        return False
    js = """
    (() => {
        const m = document.getElementById('seasonal-modal');
        if (!m || m.classList.contains('hidden')) return true;
        const btn = m.querySelector('.im-closebtn');
        if (btn) { btn.click(); return true; }
        return false;
    })()
    """
    try:
        return bool(_extract_value(await tab.execute_script(js)))
    except Exception:
        return False


async def select_seasonal_tab(tab, aba_id: str = "pedidos", timeout: float = 3.0) -> bool:
    """Seleciona uma aba dentro de #seasonal-modal via .set-navitem[data-aba=...]."""
    if not tab:
        return False
    safe_aba = json.dumps(aba_id)
    js_click = f"""
    (() => {{
        const m = document.getElementById('seasonal-modal');
        if (!m || m.classList.contains('hidden')) return JSON.stringify({{ ok: false, error: 'Modal fechado' }});
        const btn = m.querySelector(`.set-navitem[data-aba=${{{safe_aba}}}]`);
        if (!btn) return JSON.stringify({{ ok: false, error: 'Aba não encontrada' }});
        btn.click();
        return JSON.stringify({{ ok: true }});
    }})()
    """
    try:
        res = _parse_json(await tab.execute_script(js_click))
    except Exception:
        return False
    if not res or not res.get("ok"):
        return False

    start = asyncio.get_running_loop().time()
    while asyncio.get_running_loop().time() - start < timeout:
        js_ready = f"""
        (() => {{
            const m = document.getElementById('seasonal-modal');
            if (!m) return false;
            const onBtn = m.querySelector(`.set-navitem.on[data-aba=${{{safe_aba}}}]`);
            if (!onBtn) return false;
            if ({safe_aba} === 'pedidos') {{
                return !!(m.querySelector('.ss-req.ss-rena') || m.querySelector('.ss-meta-pedintes') || m.querySelector('.hw-sec'));
            }}
            if ({safe_aba} === 'trilha') {{
                return !!(m.querySelector('.ss-trilha') || m.querySelector('.ss-marco'));
            }}
            if ({safe_aba} === 'fases') {{
                return !!(m.querySelector('.ss-fase') || m.querySelector('.hw-sec'));
            }}
            return true;
        }})()
        """
        try:
            if bool(_extract_value(await tab.execute_script(js_ready))):
                await asyncio.sleep(0.15)
                return True
        except Exception:
            pass
        await asyncio.sleep(0.2)
    return True


async def _read_renas_dom(tab) -> dict:
    """Lê todos os cards da aba Renas (.ss-req.ss-rena e .ss-meta-pedintes)."""
    js = """
    (() => {
        const m = document.getElementById('seasonal-modal');
        if (!m || m.classList.contains('hidden')) {
            return JSON.stringify({ ok: false, error: 'Modal #seasonal-modal fechado.' });
        }
        const txt = (el, sel) => {
            const n = sel ? el.querySelector(sel) : el;
            return n ? (n.textContent || n.innerText || '').trim() : '';
        };
        const renas = Array.from(m.querySelectorAll('.ss-req.ss-rena')).map(card => {
            const name = card.dataset.rena || txt(card, '.ss-req-top b');
            const stars = card.querySelectorAll('.ss-stars i.on').length;
            const maxStars = card.querySelectorAll('.ss-stars i').length;
            const maxed = card.classList.contains('maxed');
            const btn = card.querySelector('button.btn');
            const canDeliver = !!(btn && !btn.disabled && btn.classList.contains('primary'));
            const lines = Array.from(card.querySelectorAll('.ss-req-line:not(.ss-premio-aviso)'))
                .map(el => (el.textContent || '').trim()).filter(Boolean);
            const notice = txt(card, '.ss-premio-aviso');
            const rewardsReady = Array.from(card.querySelectorAll('button.ss-premio.pode'))
                .map(el => (el.textContent || '').trim()).filter(Boolean);
            return { name, stars, max_stars: maxStars, maxed, can_deliver: canDeliver, lines, notice, rewards_ready: rewardsReady };
        });
        const metaCard = m.querySelector('.ss-req.ss-meta-pedintes');
        let meta = null;
        if (metaCard) {
            const btn = metaCard.querySelector('button.btn');
            meta = {
                name: txt(metaCard, '.ss-req-top b'),
                pct: txt(metaCard, '.ss-fase-tag'),
                can_deliver: !!(btn && !btn.disabled && btn.classList.contains('primary')),
                button_text: btn ? (btn.textContent || '').trim() : '',
                notice: txt(metaCard, '.ss-premio-aviso'),
            };
        }
        const sleighReady = !!m.querySelector('.set-navitem[data-aba="treno"].ss-aba-pronta');
        return JSON.stringify({ ok: true, renas, meta, sleigh_ready: sleighReady });
    })()
    """
    try:
        return _parse_json(await tab.execute_script(js)) or {
            "ok": False,
            "error": "Falha ao ler aba Renas.",
        }
    except Exception as exc:
        return {"ok": False, "error": f"Erro ao ler aba Renas: {exc}"}


async def get_renas_status(
    tab,
    auto_open: bool = True,
    close_after: bool = True,
) -> dict:
    """Abre o modal sazonal na aba Renas e retorna o status estruturado."""
    if not tab:
        return {"ok": False, "error": "Navegador não conectado."}

    opened_here = False
    if auto_open:
        try:
            was_open = bool(_extract_value(await tab.execute_script(
                "(() => { const m = document.getElementById('seasonal-modal'); return !!(m && !m.classList.contains('hidden')); })()"
            )))
        except Exception:
            was_open = False
        if not was_open:
            opened_here = await open_seasonal_modal(tab)
            if not opened_here:
                return {"ok": False, "error": "Não foi possível abrir o evento de Natal."}

    tab_ok = await select_seasonal_tab(tab, "pedidos")
    if not tab_ok:
        if opened_here and close_after:
            await close_seasonal_modal(tab)
        return {"ok": False, "error": "Aba Renas não encontrada no evento atual."}

    data = await _read_renas_dom(tab)
    if opened_here and close_after:
        await close_seasonal_modal(tab)
    return data


async def deliver_renas(
    tab,
    include_meta: bool = True,
    max_deliveries: int = 20,
    close_after: bool = True,
) -> dict:
    """
    Abre #seasonal-modal -> aba Renas (data-aba="pedidos") e clica em todos os
    botões 'Entregar' habilitados (na ordem exibida). Opcionalmente entrega na
    meta de overflow (.ss-meta-pedintes). Não resgata boosts (.ss-premio.pode)
    automaticamente para não sobrescrever boosts ativos.
    """
    if not tab:
        return {"ok": False, "message": "Navegador não conectado.", "delivered": []}

    opened_here = False
    try:
        was_open = bool(_extract_value(await tab.execute_script(
            "(() => { const m = document.getElementById('seasonal-modal'); return !!(m && !m.classList.contains('hidden')); })()"
        )))
    except Exception:
        was_open = False

    if not was_open:
        opened_here = await open_seasonal_modal(tab)
        if not opened_here:
            return {"ok": False, "message": "Não foi possível abrir o evento de Natal.", "delivered": []}

    if not await select_seasonal_tab(tab, "pedidos"):
        if opened_here and close_after:
            await close_seasonal_modal(tab)
        return {"ok": False, "message": "Aba Renas não encontrada.", "delivered": []}

    delivered = []
    for _ in range(max_deliveries):
        js_click_next = f"""
        (() => {{
            const m = document.getElementById('seasonal-modal');
            if (!m || m.classList.contains('hidden')) return JSON.stringify({{ done: true }});
            const renaCards = Array.from(m.querySelectorAll('.ss-req.ss-rena:not(.maxed)'));
            for (const card of renaCards) {{
                const btn = card.querySelector('button.btn.primary');
                if (btn && !btn.disabled) {{
                    const name = card.dataset.rena || (card.querySelector('.ss-req-top b')?.textContent || '').trim();
                    btn.click();
                    return JSON.stringify({{ done: false, kind: 'rena', name }});
                }}
            }}
            if ({'true' if include_meta else 'false'}) {{
                const metaCard = m.querySelector('.ss-req.ss-meta-pedintes');
                if (metaCard) {{
                    const btn = metaCard.querySelector('button.btn.primary');
                    if (btn && !btn.disabled) {{
                        const name = (metaCard.querySelector('.ss-req-top b')?.textContent || 'Meta').trim();
                        btn.click();
                        return JSON.stringify({{ done: false, kind: 'meta', name }});
                    }}
                }}
            }}
            return JSON.stringify({{ done: true }});
        }})()
        """
        try:
            step = _parse_json(await tab.execute_script(js_click_next))
        except Exception:
            break
        if not step or step.get("done"):
            break

        # Aguarda o servidor confirmar e re-renderizar a aba
        await asyncio.sleep(1.5)
        snapshot = await _read_renas_dom(tab)
        notice = ""
        if step.get("kind") == "rena":
            match = next((r for r in snapshot.get("renas", []) if r.get("name") == step.get("name")), None)
            if match:
                notice = match.get("notice", "")
        elif snapshot.get("meta"):
            notice = snapshot["meta"].get("notice", "")

        delivered.append({
            "kind": step.get("kind"),
            "name": step.get("name"),
            "notice": notice,
        })

        # Se o servidor ainda está confirmando ou houve erro, evita loop apertado
        low_notice = (notice or "").lower()
        if any(k in low_notice for k in ("confirmando", "não foi possível", "encerrou")):
            break

    final_status = await _read_renas_dom(tab)
    if opened_here and close_after:
        await close_seasonal_modal(tab)

    rewards_ready = []
    for r in final_status.get("renas", []):
        for rw in r.get("rewards_ready", []):
            rewards_ready.append(f"{r.get('name')}: {rw}")

    if delivered:
        msg = f"{len(delivered)} entrega(s) realizada(s)."
    else:
        msg = "Nenhuma entrega disponível no momento (sem saldo ou renas no topo)."

    return {
        "ok": True,
        "delivered": delivered,
        "rewards_ready": rewards_ready,
        "sleigh_ready": bool(final_status.get("sleigh_ready")),
        "status": final_status,
        "message": msg,
    }


def format_renas_status(data: dict) -> str:
    """Formata o status da aba Renas em Markdown para Telegram."""
    if not data.get("ok"):
        return f"ℹ️ {data.get('error', 'Indisponível.')}"

    lines = []
    renas = data.get("renas", [])
    if not renas:
        lines.append("_Nenhuma rena exibida no momento._")
    else:
        for r in renas:
            stars = "★" * r.get("stars", 0) + "☆" * max(0, r.get("max_stars", 5) - r.get("stars", 0))
            badge = " ✅" if r.get("maxed") else (" 🟢" if r.get("can_deliver") else "")
            lines.append(f"• *{r.get('name')}* `{stars}`{badge}")
            for ln in r.get("lines", [])[:1]:
                lines.append(f"   _{ln}_")
            if r.get("rewards_ready"):
                lines.append(f"   🎁 Prêmio disponível: {', '.join(r['rewards_ready'])}")

    meta = data.get("meta")
    if meta:
        st = f"🟢 {meta['button_text']}" if meta.get("can_deliver") else "⚪ indisponível"
        lines.append(f"\n⚡ *{meta.get('name') or 'Para-raios'}* ({meta.get('pct') or '?'}): {st}")

    if data.get("sleigh_ready"):
        lines.append("\n🛷 *Trenó pronto para recolher!*")

    return "\n".join(lines)


async def _ensure_seasonal_tab(tab, aba_id: str, auto_open: bool = True):
    """Garante que #seasonal-modal esteja aberto na aba desejada. Retorna (ok, opened_here, error)."""
    if not tab:
        return False, False, "Navegador não conectado."
    opened_here = False
    if auto_open:
        try:
            was_open = bool(_extract_value(await tab.execute_script(
                "(() => { const m = document.getElementById('seasonal-modal'); return !!(m && !m.classList.contains('hidden')); })()"
            )))
        except Exception:
            was_open = False
        if not was_open:
            opened_here = await open_seasonal_modal(tab)
            if not opened_here:
                return False, False, "Não foi possível abrir o evento de Natal."
    if not await select_seasonal_tab(tab, aba_id):
        if opened_here:
            await close_seasonal_modal(tab)
        return False, False, f"Aba '{aba_id}' não encontrada no evento atual."
    return True, opened_here, ""


# ================================================================
# TRILHA DO ESPÍRITO (data-aba="trilha")
# ================================================================

async def _read_trilha_dom(tab) -> dict:
    js = """
    (() => {
        const m = document.getElementById('seasonal-modal');
        if (!m || m.classList.contains('hidden')) {
            return JSON.stringify({ ok: false, error: 'Modal #seasonal-modal fechado.' });
        }
        const progress = (m.querySelector('.hw-meta-top b')?.textContent || '').trim();
        const nextTxt = (m.querySelector('.hw-meta-top span')?.textContent || '').trim();
        const steps = Array.from(m.querySelectorAll('.ss-req.ss-marco')).map((card, idx) => {
            const name = (card.querySelector('.ss-req-top b')?.textContent || '').trim();
            const req = (card.querySelector('.ss-req-line:not(.ss-premio-aviso)')?.textContent || '').trim();
            const notice = (card.querySelector('.ss-premio-aviso')?.textContent || '').trim();
            const badge = (card.querySelector('.ss-premio')?.textContent || '').trim();
            const btn = card.querySelector('button.btn');
            const canClaim = !!(btn && !btn.disabled && btn.classList.contains('primary'));
            return {
                index: idx + 1,
                name,
                req,
                notice,
                badge,
                claimed: card.classList.contains('feito'),
                can_claim: canClaim,
            };
        });
        return JSON.stringify({ ok: true, progress, next_txt: nextTxt, steps });
    })()
    """
    try:
        return _parse_json(await tab.execute_script(js)) or {
            "ok": False,
            "error": "Falha ao ler Trilha do Espírito.",
        }
    except Exception as exc:
        return {"ok": False, "error": f"Erro ao ler Trilha do Espírito: {exc}"}


async def get_trilha_status(tab, auto_open: bool = True, close_after: bool = True) -> dict:
    ok, opened_here, err = await _ensure_seasonal_tab(tab, "trilha", auto_open=auto_open)
    if not ok:
        return {"ok": False, "error": err}
    data = await _read_trilha_dom(tab)
    if opened_here and close_after:
        await close_seasonal_modal(tab)
    return data


async def claim_trilha_rewards(tab, max_claims: int = 20, close_after: bool = True) -> dict:
    """Resgata todos os prêmios liberados na aba Trilha do Espírito."""
    ok, opened_here, err = await _ensure_seasonal_tab(tab, "trilha", auto_open=True)
    if not ok:
        return {"ok": False, "claimed": [], "message": err}

    claimed = []
    for _ in range(max_claims):
        js_next = """
        (() => {
            const m = document.getElementById('seasonal-modal');
            if (!m || m.classList.contains('hidden')) return JSON.stringify({ done: true });
            const cards = Array.from(m.querySelectorAll('.ss-req.ss-marco'));
            for (const card of cards) {
                const btn = card.querySelector('button.btn.primary');
                if (btn && !btn.disabled) {
                    const name = (card.querySelector('.ss-req-top b')?.textContent || '').trim();
                    btn.click();
                    return JSON.stringify({ done: false, name });
                }
            }
            return JSON.stringify({ done: true });
        })()
        """
        try:
            step = _parse_json(await tab.execute_script(js_next))
        except Exception:
            break
        if not step or step.get("done"):
            break

        await asyncio.sleep(1.5)
        snap = await _read_trilha_dom(tab)
        match = next((s for s in snap.get("steps", []) if s.get("name") == step.get("name")), None)
        notice = match.get("notice", "") if match else ""
        claimed.append({"name": step.get("name"), "notice": notice})

        if notice and any(k in notice.lower() for k in ("não foi possível", "encerrou", "ainda não chegou")):
            break

    final_status = await _read_trilha_dom(tab)
    if opened_here and close_after:
        await close_seasonal_modal(tab)

    msg = f"{len(claimed)} prêmio(s) resgatado(s)." if claimed else "Nenhum prêmio liberado na Trilha do Espírito."
    return {"ok": True, "claimed": claimed, "status": final_status, "message": msg}


def format_trilha_status(data: dict) -> str:
    if not data.get("ok"):
        return f"ℹ️ {data.get('error', 'Indisponível.')}"
    lines = []
    if data.get("progress"):
        lines.append(f"✨ *{data['progress']}*")
    if data.get("next_txt"):
        lines.append(f"_{data['next_txt']}_")
    steps = data.get("steps", [])
    ready = [s for s in steps if s.get("can_claim")]
    done = [s for s in steps if s.get("claimed")]
    lines.append(f"📊 Marcos: *{len(done)}/{len(steps)}* concluídos · *{len(ready)}* pronto(s) para resgatar")
    for s in ready[:10]:
        lines.append(f"• 🟢 *{s.get('name')}* ({s.get('req')})")
    if not ready:
        pending = [s for s in steps if not s.get("claimed")][:3]
        for s in pending:
            lines.append(f"• ⚪ {s.get('name')} — {s.get('badge') or s.get('req')}")
    return "\n".join(lines)


# ================================================================
# FILHOS DO DRAGÃO (data-aba="fases")
# ================================================================

async def _read_filhos_dom(tab) -> dict:
    js = """
    (() => {
        const m = document.getElementById('seasonal-modal');
        if (!m || m.classList.contains('hidden')) {
            return JSON.stringify({ ok: false, error: 'Modal #seasonal-modal fechado.' });
        }
        const fases = Array.from(m.querySelectorAll('.ss-req.ss-fase')).map(card => {
            const name = (card.querySelector('.ss-req-top b')?.textContent || '').trim();
            const tag = (card.querySelector('.ss-fase-tag')?.textContent || '').trim();
            const lines = Array.from(card.querySelectorAll('.ss-req-line:not(.ss-premio-aviso)'))
                .map(el => (el.textContent || '').trim()).filter(Boolean);
            const notice = (card.querySelector('.ss-premio-aviso')?.textContent || '').trim();
            const btn = card.querySelector('button.btn');
            const isCurrent = card.classList.contains('current');
            const canFight = !!(isCurrent && btn && !btn.disabled && btn.classList.contains('primary'));
            return {
                name,
                tag,
                state: isCurrent ? 'current' : card.classList.contains('done') ? 'done' : 'future',
                won: card.classList.contains('ss-fase-venceu'),
                lines,
                notice,
                can_fight: canFight,
                button_text: btn ? (btn.textContent || '').trim() : '',
            };
        });
        return JSON.stringify({ ok: true, fases });
    })()
    """
    try:
        return _parse_json(await tab.execute_script(js)) or {
            "ok": False,
            "error": "Falha ao ler Filhos do Dragão.",
        }
    except Exception as exc:
        return {"ok": False, "error": f"Erro ao ler Filhos do Dragão: {exc}"}


async def get_filhos_status(tab, auto_open: bool = True, close_after: bool = True) -> dict:
    ok, opened_here, err = await _ensure_seasonal_tab(tab, "fases", auto_open=auto_open)
    if not ok:
        return {"ok": False, "error": err}
    data = await _read_filhos_dom(tab)
    if opened_here and close_after:
        await close_seasonal_modal(tab)
    return data


async def start_filho_boss(tab, close_on_fail: bool = True) -> dict:
    """
    Abre #seasonal-modal -> aba Filhos do dragão (data-aba="fases"),
    verifica o boss atual (.ss-fase.current) e clica em 'Enfrentar' se habilitado.
    """
    ok, opened_here, err = await _ensure_seasonal_tab(tab, "fases", auto_open=True)
    if not ok:
        return {"ok": False, "message": err}

    status = await _read_filhos_dom(tab)
    current = next((f for f in status.get("fases", []) if f.get("state") == "current"), None)
    if not current:
        if opened_here and close_on_fail:
            await close_seasonal_modal(tab)
        return {
            "ok": False,
            "message": "Nenhum filho do dragão está na cidade agora.",
            "status": status,
        }
    if not current.get("can_fight"):
        if opened_here and close_on_fail:
            await close_seasonal_modal(tab)
        return {
            "ok": False,
            "message": f"{current.get('name')}: {current.get('button_text') or 'Indisponível para enfrentar agora.'}",
            "status": status,
        }

    js_click = """
    (() => {
        const btn = document.querySelector('#seasonal-modal .ss-req.ss-fase.current button.btn.primary');
        if (!btn || btn.disabled) return JSON.stringify({ ok: false, error: 'Botão Enfrentar indisponível.' });
        btn.click();
        return JSON.stringify({ ok: true });
    })()
    """
    try:
        clicked = _parse_json(await tab.execute_script(js_click))
    except Exception as exc:
        if opened_here and close_on_fail:
            await close_seasonal_modal(tab)
        return {"ok": False, "message": f"Erro ao clicar em Enfrentar: {exc}", "status": status}

    if not clicked or not clicked.get("ok"):
        if opened_here and close_on_fail:
            await close_seasonal_modal(tab)
        return {"ok": False, "message": (clicked or {}).get("error") or "Falha ao iniciar luta.", "status": status}

    await asyncio.sleep(1.5)
    after = await _read_filhos_dom(tab)
    if not after.get("ok"):
        # Modal fechou automaticamente — sinal esperado de entrada no boss (Kye -> Q3())
        return {
            "ok": True,
            "boss_name": current.get("name"),
            "message": f"Luta iniciada contra *{current.get('name')}*!",
            "status": status,
        }

    cur_after = next((f for f in after.get("fases", []) if f.get("state") == "current"), None)
    notice = cur_after.get("notice", "") if cur_after else ""
    if opened_here and close_on_fail:
        await close_seasonal_modal(tab)
    if notice:
        return {
            "ok": False,
            "boss_name": current.get("name"),
            "message": f"Não foi possível enfrentar *{current.get('name')}*: {notice}",
            "status": after,
        }
    return {
        "ok": True,
        "boss_name": current.get("name"),
        "message": f"Comando enviado para enfrentar *{current.get('name')}*.",
        "status": after,
    }


def format_filhos_status(data: dict) -> str:
    if not data.get("ok"):
        return f"ℹ️ {data.get('error', 'Indisponível.')}"
    lines = []
    for f in data.get("fases", []):
        if f.get("state") == "current":
            icon = "🟢" if f.get("can_fight") else "🟡"
        elif f.get("state") == "done":
            icon = "✅" if f.get("won") else "⛔"
        else:
            icon = "⏳"
        lines.append(f"• {icon} *{f.get('name')}* — _{f.get('tag')}_")
        if f.get("state") == "current":
            for ln in f.get("lines", [])[:2]:
                lines.append(f"   {ln}")
            if f.get("notice"):
                lines.append(f"   ⚠️ {f['notice']}")
    return "\n".join(lines) if lines else "_Nenhuma fase encontrada._"


class NatalAutoManager:
    """Gerencia o loop periódico de auto-entrega das Renas."""

    def __init__(self, bot, action_lock, send_message, interval_seconds: int = 300):
        self.bot = bot
        self.action_lock = action_lock
        self.send_message = send_message
        self.interval_seconds = max(60, int(interval_seconds))
        self.include_meta = True
        self.running = False
        self._task: asyncio.Task | None = None
        self.total_deliveries = 0
        self.last_run_msg = "Nunca executado"

    def start(self) -> tuple[bool, str]:
        if self.running and self._task and not self._task.done():
            return False, "Auto-entrega de Renas já está ativa."
        self.running = True
        self._task = asyncio.create_task(self._loop())
        return True, f"Auto-entrega de Renas iniciada (a cada {self.interval_seconds // 60} min)."

    async def stop(self) -> tuple[bool, str]:
        if not self.running:
            return False, "Auto-entrega de Renas já está parada."
        self.running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        return True, "Auto-entrega de Renas parada."

    async def _loop(self):
        try:
            while self.running:
                if self.bot.tab and not self.action_lock.locked():
                    try:
                        async with self.action_lock:
                            res = await deliver_renas(
                                self.bot.tab,
                                include_meta=self.include_meta,
                                close_after=True,
                            )
                        delivered = res.get("delivered") or []
                        if delivered:
                            self.total_deliveries += len(delivered)
                            detalhes = "\n".join(
                                f"• *{d['name']}*" + (f": {d['notice']}" if d.get("notice") else "")
                                for d in delivered
                            )
                            self.last_run_msg = f"{len(delivered)} entrega(s)"
                            msg = f"🎄 *Natal • Auto-entrega de Renas*\n{detalhes}"
                            if res.get("rewards_ready"):
                                msg += "\n\n🎁 *Prêmios de estrela prontos:*\n• " + "\n• ".join(res["rewards_ready"])
                            await self.send_message(msg)
                        else:
                            self.last_run_msg = res.get("message", "Sem entregas")
                    except Exception as exc:
                        self.last_run_msg = f"Erro: {exc}"
                await asyncio.sleep(self.interval_seconds)
        except asyncio.CancelledError:
            pass
