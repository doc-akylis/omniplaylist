@echo off & goto :omni_bat_entry
r"""
:omni_bat_entry
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".\.venv\Scripts\python.exe" (
    echo [ERRO] Ambiente virtual ^(.venv^) nao encontrado em %~dp0
    pause
    exit /b 1
)

.\.venv\Scripts\python.exe -x "%~f0" %*
set "OMNI_EXIT=%ERRORLEVEL%"

echo.
echo Pressione qualquer tecla para fechar esta janela...
pause >nul
exit /b %OMNI_EXIT%
"""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque

# ==============================================================================
# Paleta ANSI & Constantes de Layout (largura fixa 78 cols x 19 linhas)
# ==============================================================================
RST = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"

C_BORDER = "\x1b[38;2;70;180;235m"
C_TITLE = "\x1b[1;97m"
C_AMBER = "\x1b[38;2;255;200;75m"
C_GREEN = "\x1b[38;2;95;230;140m"
C_RED = "\x1b[38;2;255;95;110m"
C_CYAN = "\x1b[38;2;90;220;255m"
C_MAGENTA = "\x1b[38;2;215;135;255m"
C_CAT = "\x1b[38;2;245;178;90m"
C_SHIRT = "\x1b[38;2;75;145;255m"
C_PAW = "\x1b[38;2;255;225;185m"
C_KEY_W = "\x1b[38;2;235;240;248m"
C_KEY_B = "\x1b[38;2;125;140;165m"
C_KEY_HIT = "\x1b[1;38;2;255;215;60m"
C_KEY_HIT2 = "\x1b[1;38;2;80;235;255m"
C_MUTED = "\x1b[38;2;140;150;170m"

BOX_WIDTH = 78
INNER_WIDTH = 76
LEFT_COL_W = 31
RIGHT_COL_W = 44
FRAME_INTERVAL = 0.19

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
SECRET_LOG_RE = re.compile(r"(Token:|ADMIN_TOKEN=|New token:|omni_admin_session=)", re.IGNORECASE)

# Notas musicais flutuantes (2 linhas, 31 chars visiveis base)
NOTE_LINES_A = [
    f"  {C_CYAN}♪{RST}       {C_AMBER}♫{RST}         {C_MAGENTA}♪{RST}     ",
    f"     {C_AMBER}♫{RST}       {C_CYAN}♪{RST}        {C_AMBER}♫{RST}  ",
    f"  {C_MAGENTA}♪{RST}    {C_CYAN}♪{RST}        {C_AMBER}♫{RST}      {C_CYAN}♪{RST} ",
    f"     {C_CYAN}♫{RST}    {C_MAGENTA}♪{RST}    {C_AMBER}♪{RST}         ",
    f" {C_AMBER}♪{RST}      {C_MAGENTA}♫{RST}        {C_CYAN}♪{RST}   {C_AMBER}♪{RST} ",
    f"    {C_CYAN}♪{RST}       {C_AMBER}♫{RST}      {C_MAGENTA}♫{RST}    ",
    f" {C_MAGENTA}♫{RST}   {C_AMBER}♪{RST}         {C_CYAN}♫{RST}       ",
    f"   {C_AMBER}♪{RST}     {C_CYAN}♫{RST}    {C_MAGENTA}♪{RST}      {C_AMBER}♫{RST} ",
]

NOTE_LINES_B = [
    f"     {C_MAGENTA}♪{RST}     {C_CYAN}♫{RST}      {C_AMBER}♪{RST}     ",
    f"  {C_CYAN}♪{RST}     {C_AMBER}♪{RST}      {C_MAGENTA}♫{RST}       ",
    f"     {C_AMBER}♫{RST}     {C_CYAN}♪{RST}      {C_AMBER}♪{RST}    ",
    f"  {C_MAGENTA}♫{RST}   {C_CYAN}♪{RST}       {C_AMBER}♫{RST}      {C_CYAN}♪{RST} ",
    f"    {C_CYAN}♫{RST}     {C_MAGENTA}♪{RST}     {C_AMBER}♫{RST}     ",
    f"  {C_AMBER}♪{RST}    {C_MAGENTA}♫{RST}    {C_CYAN}♪{RST}         ",
    f"     {C_CYAN}♪{RST}   {C_AMBER}♫{RST}     {C_MAGENTA}♪{RST}    {C_CYAN}♪{RST} ",
    f"  {C_AMBER}♫{RST}       {C_MAGENTA}♪{RST}      {C_CYAN}♪{RST}    ",
]

# 8 poses continuas do Keyboard Cat (cabeca, olhos, camisa azul, cauda e patas)
# Cada frame: (ears, face, shirt, paws, active_keys_tuple)
CAT_FRAMES: list[tuple[str, str, str, str, tuple[int, ...]]] = [
    (r" /\___/\ ", "(  o.o  )", "/(  =  )\\", " (_/   \\_)", (0, 3)),
    (r" /\___/\ ", "(  ^.^  )", "/(  =  )\\", " (\\_   \\_)", (1, 4)),
    (r" /\___/\ ", "(  o.o  )", " (  =  )\\", " (_/   /_)", (2, 5)),
    (r" /\___/\ ", "(  o.O  )", "/(  =  ) ", " (_|   |_)", (0, 2, 4)),
    (r" /\___/\ ", "(  ^.^  )", "/(  =  )\\", " (\\_   /_)", (3, 5)),
    (r" /\___/\ ", "(  -.-  )", " (  =  )\\", " (_/   \\_)", (1, 3)),
    (r" /\___/\ ", "(  o.o  )", "/(  =  )\\", " (\\_   |_)", (2, 4)),
    (r" /\___/\ ", "(  ^o^  )", "/(  =  ) ", " (_|   \\_)", (0, 4, 5)),
]

EQ_BARS = [" ", "▁", "▂", "▃", "▄", "▅", "▆", "▇", "█"]
EQ_PATTERNS = [
    [3, 6, 8, 5, 7, 4, 6, 2],
    [5, 8, 6, 7, 4, 6, 3, 5],
    [7, 5, 4, 8, 6, 3, 7, 4],
    [4, 7, 8, 6, 5, 8, 4, 6],
    [2, 5, 7, 4, 8, 6, 5, 3],
    [6, 4, 5, 7, 6, 5, 8, 4],
    [8, 6, 4, 5, 7, 4, 6, 7],
    [5, 7, 6, 3, 5, 8, 4, 6],
]


def visible_len(text: str) -> int:
    """Return printable column count ignoring ANSI SGR escapes."""
    return len(ANSI_RE.sub("", text))


def pad_visible(text: str, width: int, align: str = "left") -> str:
    """Pad or trim a string with ANSI escapes to exact printable width."""
    vlen = visible_len(text)
    if vlen == width:
        return text
    if vlen > width:
        # Strip ANSI when truncating to avoid cutting mid-escape
        plain = ANSI_RE.sub("", text)
        if width <= 3:
            return plain[:width]
        return plain[: width - 3] + "..."
    pad = width - vlen
    if align == "center":
        left = pad // 2
        right = pad - left
        return (" " * left) + text + (" " * right)
    if align == "right":
        return (" " * pad) + text
    return text + (" " * pad)


def sanitize_log_line(line: str, max_len: int = 68) -> str:
    """Clean control characters and prevent secret leakage in UI log lines."""
    no_ansi = ANSI_RE.sub("", line or "")
    cleaned = CTRL_RE.sub(" ", no_ansi).strip()
    if not cleaned:
        return ""
    if SECRET_LOG_RE.search(cleaned):
        return "[segredo ocultado por seguranca]"
    if len(cleaned) > max_len:
        return cleaned[: max_len - 3] + "..."
    return cleaned


def enable_windows_ansi() -> bool:
    """Enable UTF-8 output and Windows VT100 escape processing; return True if interactive TTY."""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if os.name == "nt":
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
            mode = ctypes.c_uint32()
            if handle and kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        except Exception:
            os.system("")

    return bool(sys.stdout.isatty())


def render_cat_lines(frame_idx: int) -> list[str]:
    """Return 4 colorized ASCII lines for the Keyboard Cat pose at frame_idx."""
    ears, face, shirt, paws, _ = CAT_FRAMES[frame_idx % len(CAT_FRAMES)]
    return [
        f"{C_CAT}{ears}{RST}",
        f"{C_CAT}{face}{RST}",
        f"{C_SHIRT}{shirt}{RST}",
        f"{C_PAW}{paws}{RST}",
    ]


def render_piano_lines(frame_idx: int, compact: bool = False) -> list[str]:
    """Return 5 colorized ASCII lines for the keyboard with pressed keys highlighted."""
    _, _, _, _, active = CAT_FRAMES[frame_idx % len(CAT_FRAMES)]
    labels = ["C", "D", "E", "F", "G", "A"]

    def key_cell(idx: int, txt: str) -> str:
        if idx in active:
            col = C_KEY_HIT if idx % 2 == 0 else C_KEY_HIT2
            return f"{col}{txt}{RST}"
        return f"{C_KEY_W}{txt}{RST}"

    if compact:
        # 25 chars visiveis -> cabe com folga em 31 chars da coluna esquerda
        top = f"{C_KEY_W}┌──┬─┬──┬─┬──┬──┬─┬──┬─┐{RST}"
        row1 = (
            f"{C_KEY_W}│{RST}{key_cell(0, '  ')}{C_KEY_B}│█│{RST}"
            f"{key_cell(1, '  ')}{C_KEY_B}│█│{RST}"
            f"{key_cell(2, '  ')}{C_KEY_W}│{RST}"
            f"{key_cell(3, '  ')}{C_KEY_B}│█│{RST}"
            f"{key_cell(4, '  ')}{C_KEY_B}│█│{RST}"
        )
        row2 = (
            f"{C_KEY_W}│{RST}{key_cell(0, '  ')}{C_KEY_B}└─┘{RST}"
            f"{key_cell(1, ' ')}{C_KEY_B}└─┘{RST}"
            f"{key_cell(2, '  ')}{C_KEY_W}│{RST}"
            f"{key_cell(3, ' ')}{C_KEY_B}└─┘{RST}"
            f"{key_cell(4, ' ')}{C_KEY_B}└─┘{RST}"
        )
        row3 = (
            f"{C_KEY_W}│{RST}{key_cell(0, ' C ')}{C_KEY_W}│{RST}"
            f"{key_cell(1, ' D ')}{C_KEY_W}│{RST}"
            f"{key_cell(2, ' E ')}{C_KEY_W}│{RST}"
            f"{key_cell(3, ' F ')}{C_KEY_W}│{RST}"
            f"{key_cell(4, ' G ')}{C_KEY_W}│{RST}"
            f"{key_cell(5, ' A ')}{C_KEY_W}│{RST}"
        )
        bot = f"{C_KEY_W}└───┴───┴───┴───┴───┴───┘{RST}"
        return [top, row1, row2, row3, bot]

    # Palco largo centralizado (STARTING) -> 31 chars visiveis
    top = f"{C_KEY_W}┌───┬─┬───┬─┬───┬───┬─┬───┬─┬─┐{RST}"
    row1 = (
        f"{C_KEY_W}│{RST}{key_cell(0, '   ')}{C_KEY_B}│█│{RST}"
        f"{key_cell(1, '   ')}{C_KEY_B}│█│{RST}"
        f"{key_cell(2, '   ')}{C_KEY_W}│{RST}"
        f"{key_cell(3, '   ')}{C_KEY_B}│█│{RST}"
        f"{key_cell(4, '   ')}{C_KEY_B}│█│{RST}"
        f"{key_cell(5, ' ')}{C_KEY_W}│{RST}"
    )
    row2 = (
        f"{C_KEY_W}│{RST}{key_cell(0, '   ')}{C_KEY_B}└─┘{RST}"
        f"{key_cell(1, '  ')}{C_KEY_B}└─┘{RST}"
        f"{key_cell(2, '   ')}{C_KEY_W}│{RST}"
        f"{key_cell(3, '  ')}{C_KEY_B}└─┘{RST}"
        f"{key_cell(4, '  ')}{C_KEY_B}└─┘{RST}"
        f"{key_cell(5, ' ')}{C_KEY_W}│{RST}"
    )
    cells = [key_cell(i, f" {labels[i]}  " if i in (0, 2, 5) else f" {labels[i]} ") for i in range(6)]
    row3 = f"{C_KEY_W}│{RST}" + f"{C_KEY_W}│{RST}".join(cells) + f"{C_KEY_W}│{RST}"
    bot = f"{C_KEY_W}└────┴───┴────┴───┴───┴───────┘{RST}"
    return [top, row1, row2, row3, bot]


def render_equalizer(frame_idx: int) -> str:
    """Return a compact 8-bar ANSI visualizer line for ONLINE mode."""
    pat = EQ_PATTERNS[frame_idx % len(EQ_PATTERNS)]
    pieces = []
    for i, level in enumerate(pat):
        ch = EQ_BARS[level]
        col = C_GREEN if level <= 4 else (C_CYAN if level <= 6 else C_AMBER)
        pieces.append(f"{col}{ch}{ch}{RST}" if i % 2 == 0 else f"{col}{ch}{RST}")
    return f"{C_MUTED}[{RST}" + " ".join(pieces) + f"{C_MUTED}]{RST}"


def build_starting_dynamic_rows(
    frame_idx: int,
    progress_pct: int,
    stage_text: str,
    steps: dict[str, str],
    last_log: str,
) -> dict[int, str]:
    """Return map of {screen_row_1based: inner_76_char_line} for STARTING mode."""
    idx = frame_idx % len(NOTE_LINES_A)
    cat = render_cat_lines(frame_idx)
    piano = render_piano_lines(frame_idx, compact=False)

    filled = max(0, min(20, round(progress_pct / 5)))
    bar = f"{C_CYAN}{'█' * filled}{C_MUTED}{'░' * (20 - filled)}{RST}"
    pct_str = f"{C_AMBER}{progress_pct:3d}%{RST}"
    prog_line = f"  [{bar}] {pct_str}  {C_TITLE}{stage_text}{RST}"

    def step_badge(key: str, label: str) -> str:
        st = steps.get(key, "pending")
        if st == "done":
            return f"{C_GREEN}[✓] {label}{RST}"
        if st == "active":
            return f"{C_AMBER}[►] {label}{RST}"
        if st == "error":
            return f"{C_RED}[✖] {label}{RST}"
        return f"{C_MUTED}[ ] {label}{RST}"

    checklist = (
        f"  {step_badge('venv', '.venv')}   "
        f"{step_badge('auth', 'Auth bootstrap')}   "
        f"{step_badge('server', 'FastAPI')}   "
        f"{step_badge('health', 'HTTP 200')}"
    )
    log_disp = last_log or "Aguardando inicializacao dos servicos locais..."

    rows: dict[int, str] = {
        4: pad_visible(NOTE_LINES_A[idx], INNER_WIDTH, "center"),
        5: pad_visible(NOTE_LINES_B[idx], INNER_WIDTH, "center"),
        6: pad_visible(cat[0], INNER_WIDTH, "center"),
        7: pad_visible(cat[1], INNER_WIDTH, "center"),
        8: pad_visible(cat[2], INNER_WIDTH, "center"),
        9: pad_visible(cat[3], INNER_WIDTH, "center"),
        10: pad_visible(piano[0], INNER_WIDTH, "center"),
        11: pad_visible(piano[1], INNER_WIDTH, "center"),
        12: pad_visible(piano[2], INNER_WIDTH, "center"),
        13: pad_visible(piano[3], INNER_WIDTH, "center"),
        14: pad_visible(piano[4], INNER_WIDTH, "center"),
        16: pad_visible(prog_line, INNER_WIDTH),
        17: pad_visible(checklist, INNER_WIDTH),
        18: pad_visible(f"  {C_MUTED}LOG:{RST} {C_CYAN}{log_disp}{RST}", INNER_WIDTH),
    }
    return rows


def draw_static_starting() -> None:
    """Draw outer frame and header for STARTING mode once."""
    top = f"{C_BORDER}┌{'─' * INNER_WIDTH}┐{RST}"
    hdr_left = f"  {C_TITLE}OMNIPLAYLIST 2.2{RST} {C_MUTED}:: KEYBOARD CAT BOOT{RST}"
    hdr_right = f"{C_AMBER}[ ● STARTING ]{RST}  "
    gap = " " * max(1, INNER_WIDTH - visible_len(hdr_left) - visible_len(hdr_right))
    hdr = f"{C_BORDER}│{RST}{pad_visible(hdr_left + gap + hdr_right, INNER_WIDTH)}{C_BORDER}│{RST}"
    mid = f"{C_BORDER}├{'─' * INNER_WIDTH}┤{RST}"
    empty = f"{C_BORDER}│{RST}{' ' * INNER_WIDTH}{C_BORDER}│{RST}"
    bot = f"{C_BORDER}└{'─' * INNER_WIDTH}┘{RST}"

    lines = [
        top,
        hdr,
        mid,
        *(empty for _ in range(11)),
        mid,
        empty,
        empty,
        empty,
        bot,
    ]
    sys.stdout.write("\x1b[?25l\x1b[2J\x1b[H" + "\n".join(lines))
    sys.stdout.flush()


def update_starting_frame(
    frame_idx: int,
    progress_pct: int,
    stage_text: str,
    steps: dict[str, str],
    last_log: str,
) -> None:
    """Update only interior rows of STARTING mode using cursor positioning."""
    rows = build_starting_dynamic_rows(frame_idx, progress_pct, stage_text, steps, last_log)
    ops = [f"\x1b[{r};2H{content}" for r, content in rows.items()]
    sys.stdout.write("".join(ops))
    sys.stdout.flush()


def build_online_left_rows(frame_idx: int) -> dict[int, str]:
    """Return map of {screen_row_1based: left_31_char_line} for ONLINE stage."""
    idx = frame_idx % len(NOTE_LINES_A)
    cat = render_cat_lines(frame_idx)
    piano = render_piano_lines(frame_idx, compact=True)
    eq = render_equalizer(frame_idx)
    pulse = f"{C_CYAN}♪{RST} {C_GREEN}GROOVE ATIVO{RST} {C_AMBER}♫{RST}" if idx % 2 == 0 else f"{C_AMBER}♫{RST} {C_CYAN}LIVE DECK{RST} {C_MAGENTA}♪{RST}"

    return {
        4: pad_visible(NOTE_LINES_A[idx], LEFT_COL_W, "center"),
        5: pad_visible(NOTE_LINES_B[idx], LEFT_COL_W, "center"),
        6: pad_visible(cat[0], LEFT_COL_W, "center"),
        7: pad_visible(cat[1], LEFT_COL_W, "center"),
        8: pad_visible(cat[2], LEFT_COL_W, "center"),
        9: pad_visible(cat[3], LEFT_COL_W, "center"),
        10: pad_visible(piano[0], LEFT_COL_W, "center"),
        11: pad_visible(piano[1], LEFT_COL_W, "center"),
        12: pad_visible(piano[2], LEFT_COL_W, "center"),
        13: pad_visible(piano[3], LEFT_COL_W, "center"),
        14: pad_visible(piano[4], LEFT_COL_W, "center"),
        15: pad_visible(eq, LEFT_COL_W, "center"),
        16: pad_visible(pulse, LEFT_COL_W, "center"),
    }


def format_uptime(seconds: float) -> str:
    total = max(0, int(seconds))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    return f"{hrs:02d}:{mins:02d}:{secs:02d}"


def draw_static_online(info: dict[str, str], uptime_sec: float, health_text: str, health_ok: bool) -> None:
    """Clear once and draw the 2-column ONLINE Studio Console layout."""
    top = f"{C_BORDER}┌{'─' * INNER_WIDTH}┐{RST}"
    hdr_left = f"  {C_TITLE}OMNIPLAYLIST 2.2{RST} {C_MUTED}:: STUDIO CONSOLE{RST}"
    hdr_right = f"{C_MUTED}UP {format_uptime(uptime_sec)}{RST}  {C_GREEN}[ ● ONLINE ]{RST}  "
    gap = " " * max(1, INNER_WIDTH - visible_len(hdr_left) - visible_len(hdr_right))
    hdr = f"{C_BORDER}│{RST}{pad_visible(hdr_left + gap + hdr_right, INNER_WIDTH)}{C_BORDER}│{RST}"
    mid_top = f"{C_BORDER}├{'─' * LEFT_COL_W}┬{'─' * RIGHT_COL_W}┤{RST}"
    mid_bot = f"{C_BORDER}├{'─' * LEFT_COL_W}┴{'─' * RIGHT_COL_W}┤{RST}"
    bot = f"{C_BORDER}└{'─' * INNER_WIDTH}┘{RST}"

    h_col = C_GREEN if health_ok else C_AMBER
    right_rows = {
        4: f" {C_MUTED}Estado:{RST}  {C_GREEN}● ONLINE{RST} {C_MUTED}(PID {info['pid']}){RST}",
        5: f" {C_MUTED}Modo:{RST}    {C_CYAN}{info['mode']}{RST} {C_MUTED}({info['bind']}){RST}",
        6: f" {C_MUTED}URL:{RST}     {C_TITLE}{info['url']}{RST}",
        7: f" {C_MUTED}Saude:{RST}   {h_col}{health_text}{RST}",
        8: f" {C_MUTED}{'─' * (RIGHT_COL_W - 2)}{RST}",
        9: f" {C_MUTED}Token:{RST}   {C_AMBER}{info['token_src']}{RST}",
        10: f" {C_MUTED}Obter:{RST}   {C_TITLE}.\\.venv\\Scripts\\python.exe -m{RST}",
        11: f"          {C_TITLE}app.core.auth show-status --reveal{RST}",
        12: f" {C_MUTED}Login:{RST}   Clique em {C_AMBER}ENTRAR{RST} na barra lateral",
        13: f"          e cole o token administrativo",
        14: f" {C_MUTED}{'─' * (RIGHT_COL_W - 2)}{RST}",
        15: f" {C_MUTED}Status:{RST}  Keyboard Cat ativo enquanto rodar",
        16: f" {C_MUTED}Sair:{RST}    Pressione {C_TITLE}Ctrl+C{RST} para encerrar",
    }

    lines = [top, hdr, mid_top]
    for r in range(4, 17):
        left_txt = " " * LEFT_COL_W
        right_txt = pad_visible(right_rows[r], RIGHT_COL_W)
        lines.append(f"{C_BORDER}│{RST}{left_txt}{C_BORDER}│{RST}{right_txt}{C_BORDER}│{RST}")
    lines.append(mid_bot)
    lines.append(f"{C_BORDER}│{RST}{pad_visible(f'  {C_MUTED}LOG:{RST} {C_CYAN}Servidor online.{RST}', INNER_WIDTH)}{C_BORDER}│{RST}")
    lines.append(bot)

    sys.stdout.write("\x1b[?25l\x1b[2J\x1b[H" + "\n".join(lines))
    sys.stdout.flush()


def update_online_frame(
    frame_idx: int,
    uptime_sec: float,
    health_text: str,
    health_ok: bool,
    last_log: str,
    prev_log: str,
    prev_health: tuple[str, bool] | None,
) -> tuple[str, tuple[str, bool]]:
    """Update only dynamic regions in ONLINE mode (left stage, uptime, changed health/log)."""
    ops: list[str] = []

    # 1. Atualizar uptime e pulso no cabecalho (linha 2)
    note_pulse = f"{C_CYAN}♪{RST}" if frame_idx % 2 == 0 else f"{C_AMBER}♫{RST}"
    hdr_right = f"{note_pulse} {C_MUTED}UP {format_uptime(uptime_sec)}{RST}  {C_GREEN}[ ● ONLINE ]{RST}  "
    hdr_col = 2 + INNER_WIDTH - visible_len(hdr_right)
    ops.append(f"\x1b[2;{hdr_col}H{hdr_right}")

    # 2. Atualizar coluna esquerda do Keyboard Cat (linhas 4..16, col 2)
    for row, content in build_online_left_rows(frame_idx).items():
        ops.append(f"\x1b[{row};2H{content}")

    # 3. Atualizar linha de saude na coluna direita apenas se mudou
    right_start_col = 2 + LEFT_COL_W + 1
    cur_health = (health_text, health_ok)
    if cur_health != prev_health:
        h_col = C_GREEN if health_ok else C_AMBER
        h_cell = pad_visible(f" {C_MUTED}Saude:{RST}   {h_col}{health_text}{RST}", RIGHT_COL_W)
        ops.append(f"\x1b[7;{right_start_col}H{h_cell}")

    # 4. Atualizar barra inferior de log apenas se mudou
    if last_log != prev_log:
        log_line = pad_visible(f"  {C_MUTED}LOG:{RST} {C_CYAN}{last_log}{RST}", INNER_WIDTH)
        ops.append(f"\x1b[18;2H{log_line}")

    sys.stdout.write("".join(ops))
    sys.stdout.flush()
    return last_log, cur_health


def check_port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    """Return True if a TCP service is already listening on host:port."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def probe_http_health(url: str, timeout: float = 0.6) -> tuple[bool, int | None, str]:
    """Probe /api/system/security bypassing proxies; return (ok, status_code, label)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, method="GET")
    t0 = time.monotonic()
    try:
        with opener.open(req, timeout=timeout) as resp:
            ms = int((time.monotonic() - t0) * 1000)
            code = getattr(resp, "status", 200)
            return code == 200, code, f"HTTP {code} OK ({ms}ms)"
    except urllib.error.HTTPError as exc:
        return False, exc.code, f"HTTP {exc.code}"
    except Exception:
        return False, None, "Aguardando resposta HTTP..."


def run_non_tty() -> int:
    """Plain console fallback when stdout is not an interactive terminal."""
    print("[OmniPlaylist 2.2] Iniciando bootstrap administrativo...")
    boot = subprocess.run([sys.executable, "-m", "app.core.auth", "bootstrap"], check=False)
    if boot.returncode != 0:
        print(f"[ERRO] Falha no bootstrap administrativo (exit={boot.returncode}).")
        return boot.returncode

    from app.config import get_settings

    cfg = get_settings()
    host = cfg.effective_bind_host()
    dhost = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{dhost}:{cfg.PORT}"
    src = "ENV(ADMIN_TOKEN)" if (cfg.ADMIN_TOKEN or "").strip() else str(cfg.ADMIN_TOKEN_FILE)
    print(f"[OmniPlaylist 2.2] Modo={cfg.exposure_mode()} URL={url} TokenSrc={src}")
    print(r"[OmniPlaylist 2.2] Obter token: .\.venv\Scripts\python.exe -m app.core.auth show-status --reveal")

    proc = subprocess.Popen([sys.executable, "main.py"])
    try:
        return proc.wait()
    except KeyboardInterrupt:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.terminate()
        return 0


def run_launcher() -> int:
    """Run animated STARTING -> ONLINE launcher supervising auth bootstrap and main.py."""
    is_tty = enable_windows_ansi()
    if not is_tty:
        return run_non_tty()

    steps = {"venv": "done", "auth": "active", "server": "pending", "health": "pending"}
    progress_pct = 20
    stage_text = "Validando credencial administrativa (bootstrap)..."
    log_buf: deque[str] = deque(maxlen=25)
    log_lock = threading.Lock()
    stop_event = threading.Event()
    frame_idx = 0

    draw_static_starting()
    update_starting_frame(frame_idx, progress_pct, stage_text, steps, "Executando app.core.auth bootstrap...")

    proc: subprocess.Popen[str] | None = None
    last_term_size = shutil.get_terminal_size((80, 25))

    def maybe_redraw_starting() -> None:
        nonlocal last_term_size
        cur = shutil.get_terminal_size((80, 25))
        if cur != last_term_size:
            last_term_size = cur
            draw_static_starting()

    try:
        # Etapa 2: Bootstrap em thread para manter o Keyboard Cat animado
        boot_result: dict[str, object] = {}

        def _do_bootstrap() -> None:
            res = subprocess.run(
                [sys.executable, "-m", "app.core.auth", "bootstrap"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            boot_result["proc"] = res

        t_boot = threading.Thread(target=_do_bootstrap, daemon=True)
        t_boot.start()
        while t_boot.is_alive():
            maybe_redraw_starting()
            frame_idx += 1
            progress_pct = min(40, progress_pct + 2)
            update_starting_frame(frame_idx, progress_pct, stage_text, steps, "Executando app.core.auth bootstrap...")
            time.sleep(FRAME_INTERVAL)

        boot_res = boot_result.get("proc")
        if not isinstance(boot_res, subprocess.CompletedProcess) or boot_res.returncode != 0:
            code = boot_res.returncode if isinstance(boot_res, subprocess.CompletedProcess) else 1
            sys.stdout.write(f"\x1b[0m\x1b[?25h\x1b[21;1H\n{C_RED}[✖] Falha no bootstrap administrativo (exit={code}).{RST}\n")
            if isinstance(boot_res, subprocess.CompletedProcess):
                for line in (boot_res.stdout + "\n" + boot_res.stderr).splitlines():
                    clean = sanitize_log_line(line, 110)
                    if clean:
                        print(f"    {clean}")
            return int(code)

        boot_summary = sanitize_log_line(boot_res.stdout.splitlines()[0] if boot_res.stdout else "Bootstrap OK")
        with log_lock:
            log_buf.append(boot_summary or "Credencial administrativa pronta.")

        # Etapa 3: Carregar configuracoes reais e checar porta previamente
        steps["auth"] = "done"
        steps["server"] = "active"
        progress_pct = 55
        stage_text = "Carregando configuracoes e iniciando FastAPI..."

        from app.config import get_settings

        cfg = get_settings()
        bind_host = cfg.effective_bind_host()
        display_host = "127.0.0.1" if bind_host in ("0.0.0.0", "::") else bind_host
        port = cfg.PORT
        url = f"http://{display_host}:{port}"
        health_url = f"{url}/api/system/security"
        token_src = "ENV(ADMIN_TOKEN)" if (cfg.ADMIN_TOKEN or "").strip() else str(cfg.ADMIN_TOKEN_FILE)
        port_was_busy = check_port_open(display_host, port)

        # Etapa 4: Iniciar backend real (main.py) com drenagem de logs em thread
        child_env = os.environ.copy()
        child_env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "main.py"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
        )

        saw_uvicorn_ready = False

        def _drain_stdout() -> None:
            nonlocal saw_uvicorn_ready
            assert proc is not None and proc.stdout is not None
            for raw in proc.stdout:
                if "Application startup complete" in raw or "Uvicorn running on" in raw:
                    saw_uvicorn_ready = True
                clean = sanitize_log_line(raw)
                if clean:
                    with log_lock:
                        log_buf.append(clean)
                if stop_event.is_set():
                    break

        t_log = threading.Thread(target=_drain_stdout, daemon=True)
        t_log.start()

        # Etapa 5: Thread de sondagem de saude HTTP real
        health_state: dict[str, object] = {"ok": False, "label": "Aguardando servidor HTTP..."}
        health_lock = threading.Lock()
        online_mode = False

        def _health_worker() -> None:
            while not stop_event.is_set():
                if proc is not None and proc.poll() is not None:
                    break
                # Se a porta ja estava ocupada antes de subir main.py, so aceitar se este proc logou startup
                if port_was_busy and not saw_uvicorn_ready:
                    with health_lock:
                        health_state["ok"] = False
                        health_state["label"] = f"Porta {port} ocupada — verificando..."
                else:
                    ok, _code, lbl = probe_http_health(health_url)
                    with health_lock:
                        health_state["ok"] = ok
                        health_state["label"] = lbl
                sleep_for = 3.0 if online_mode else 0.25
                stop_event.wait(sleep_for)

        t_health = threading.Thread(target=_health_worker, daemon=True)
        t_health.start()

        # Loop STARTING ate servidor responder HTTP 200 (ou falhar)
        steps["server"] = "done"
        steps["health"] = "active"
        progress_pct = 75
        stage_text = f"Aguardando resposta HTTP em {url}..."

        while True:
            rc = proc.poll()
            if rc is not None:
                stop_event.set()
                sys.stdout.write(
                    f"\x1b[0m\x1b[?25h\x1b[21;1H\n{C_RED}[✖] O servidor encerrou durante a inicializacao (exit={rc}).{RST}\n"
                )
                with log_lock:
                    for item in list(log_buf)[-12:]:
                        print(f"    {item}")
                return rc if rc != 0 else 1

            with health_lock:
                is_healthy = bool(health_state["ok"])
                h_lbl = str(health_state["label"])
            with log_lock:
                cur_log = log_buf[-1] if log_buf else stage_text

            if is_healthy:
                steps["health"] = "done"
                progress_pct = 100
                stage_text = "Sistema pronto! Transicionando para painel ONLINE..."
                update_starting_frame(frame_idx, progress_pct, stage_text, steps, cur_log)
                time.sleep(0.25)
                break

            maybe_redraw_starting()
            frame_idx += 1
            if progress_pct < 95:
                progress_pct += 1
            update_starting_frame(frame_idx, progress_pct, stage_text, steps, f"{h_lbl} | {cur_log}"[:68])
            time.sleep(FRAME_INTERVAL)

        # Etapa 6: Transicao para layout ONLINE 2 colunas (animacao continua)
        online_mode = True
        started_at = time.monotonic()
        info = {
            "pid": str(proc.pid),
            "mode": cfg.exposure_mode(),
            "bind": f"{bind_host}:{port}",
            "url": url,
            "token_src": token_src,
        }
        with health_lock:
            cur_health_ok = bool(health_state["ok"])
            cur_health_lbl = str(health_state["label"])
        draw_static_online(info, 0.0, cur_health_lbl, cur_health_ok)
        prev_log = ""
        prev_health: tuple[str, bool] | None = (cur_health_lbl, cur_health_ok)

        while True:
            rc = proc.poll()
            if rc is not None:
                stop_event.set()
                sys.stdout.write(
                    f"\x1b[0m\x1b[?25h\x1b[21;1H\n{C_RED}[✖] Servidor OmniPlaylist interrompido inesperadamente (exit={rc}).{RST}\n"
                )
                with log_lock:
                    for item in list(log_buf)[-12:]:
                        print(f"    {item}")
                return rc if rc != 0 else 1

            cur_size = shutil.get_terminal_size((80, 25))
            with health_lock:
                cur_health_ok = bool(health_state["ok"])
                cur_health_lbl = str(health_state["label"])
            with log_lock:
                cur_log = log_buf[-1] if log_buf else "Servidor operando normalmente."

            if cur_size != last_term_size:
                last_term_size = cur_size
                draw_static_online(info, time.monotonic() - started_at, cur_health_lbl, cur_health_ok)
                prev_log = ""
                prev_health = None

            frame_idx += 1
            prev_log, prev_health = update_online_frame(
                frame_idx,
                time.monotonic() - started_at,
                cur_health_lbl,
                cur_health_ok,
                cur_log,
                prev_log,
                prev_health,
            )
            time.sleep(FRAME_INTERVAL)

    except KeyboardInterrupt:
        stop_event.set()
        sys.stdout.write(f"\x1b[0m\x1b[?25h\x1b[21;1H\n{C_AMBER}[!] Ctrl+C detectado — encerrando OmniPlaylist...{RST}\n")
        sys.stdout.flush()
        if proc is not None and proc.poll() is None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
        print(f"{C_GREEN}OmniPlaylist encerrado com seguranca.{RST}")
        return 0
    finally:
        stop_event.set()
        sys.stdout.write(f"{RST}\x1b[?25h")
        sys.stdout.flush()
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


if __name__ == "__main__":
    # Ignora SIGINT em favor do KeyboardInterrupt limpo do Python
    signal.signal(signal.SIGINT, signal.default_int_handler)
    raise SystemExit(run_launcher())
