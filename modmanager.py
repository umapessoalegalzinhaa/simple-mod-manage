from __future__ import annotations

import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Callable, Optional

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    class DnDRoot(TkinterDnD.Tk):
        dnd_available = True
except Exception:
    DND_FILES = None

    class DnDRoot(tk.Tk):
        dnd_available = False


APP_NAME = "ModManager"
APP_VERSION = "1.0.0"
GORILLA_TAG_APP_ID = "1533390"
GITHUB_API = "https://api.github.com/repos"
BEPINEX_REPO = "BepInEx/BepInEx"
UTILLA_REPO = "legoandmars/Utilla"

APP_DATA = Path(os.environ.get("APPDATA", Path.home() / ".config")) / APP_NAME
BACKUP_ROOT = APP_DATA / "Backups"
LOG_ROOT = APP_DATA / "Logs"
SETTINGS_FILE = APP_DATA / "settings.json"

APP_DATA.mkdir(parents=True, exist_ok=True)
BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
LOG_ROOT.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    filename=LOG_ROOT / "modmanager.log",
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    encoding="utf-8",
)


def read_settings() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def write_settings(settings: dict) -> None:
    SETTINGS_FILE.write_text(json.dumps(settings, indent=2), encoding="utf-8")


def _steam_registry_paths() -> list[Path]:
    paths: list[Path] = []
    if os.name != "nt":
        return paths
    try:
        import winreg

        keys = [
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam"),
        ]
        for hive, key_name in keys:
            try:
                with winreg.OpenKey(hive, key_name) as key:
                    for value_name in ("SteamPath", "InstallPath"):
                        try:
                            value, _ = winreg.QueryValueEx(key, value_name)
                            if value:
                                paths.append(Path(os.path.expandvars(str(value))))
                        except OSError:
                            pass
            except OSError:
                pass
    except ImportError:
        pass
    return paths


def steam_roots() -> list[Path]:
    candidates = _steam_registry_paths()
    for env_name in ("PROGRAMFILES(X86)", "PROGRAMFILES", "PROGRAMW6432"):
        base = os.environ.get(env_name)
        if base:
            candidates.append(Path(base) / "Steam")
    candidates.extend(
        [
            Path("C:/Steam"),
            Path("D:/Steam"),
            Path.home() / ".steam/steam",
            Path.home() / ".local/share/Steam",
        ]
    )
    unique: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        try:
            key = str(candidate.expanduser().resolve()).casefold()
        except OSError:
            key = str(candidate).casefold()
        if key not in seen and candidate.exists():
            seen.add(key)
            unique.append(candidate)
    return unique


def parse_libraryfolders(vdf_path: Path) -> list[Path]:
    libraries: list[Path] = []
    try:
        content = vdf_path.read_text(encoding="utf-8", errors="replace")
        for match in re.finditer(r'"path"\s*"((?:\\.|[^"])*)"', content, re.IGNORECASE):
            raw = match.group(1).replace("\\\\", "\\").replace("\\\"", '"')
            libraries.append(Path(raw))
    except OSError:
        pass
    return libraries


def detect_gorilla_tag() -> Optional[Path]:
    libraries: list[Path] = []
    for root in steam_roots():
        libraries.append(root)
        vdf = root / "steamapps" / "libraryfolders.vdf"
        libraries.extend(parse_libraryfolders(vdf))

    unique: list[Path] = []
    seen: set[str] = set()
    for library in libraries:
        try:
            key = str(library.resolve()).casefold()
        except OSError:
            key = str(library).casefold()
        if key not in seen:
            seen.add(key)
            unique.append(library)

    for library in unique:
        steamapps = library / "steamapps"
        manifest = steamapps / f"appmanifest_{GORILLA_TAG_APP_ID}.acf"
        game_dir = steamapps / "common" / "Gorilla Tag"
        if manifest.is_file() and game_dir.is_dir():
            if (game_dir / "Gorilla Tag.exe").is_file():
                return game_dir

    # Fallback: find the executable in known Steam library folders.
    for library in unique:
        common = library / "steamapps" / "common"
        candidate = common / "Gorilla Tag"
        if (candidate / "Gorilla Tag.exe").is_file():
            return candidate
    return None


def safe_extract_zip(archive: Path, destination: Path, overwrite: bool = True) -> list[Path]:
    """Extract ZIP contents while rejecting traversal paths and symlinks."""
    extracted: list[Path] = []
    destination_resolved = destination.resolve()
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            member = PurePosixPath(info.filename.replace("\\", "/"))
            if member.is_absolute() or any(part in ("..", "") for part in member.parts):
                raise ValueError(f"Caminho inseguro no ZIP: {info.filename}")
            # Do not extract Unix symlink entries.
            unix_mode = (info.external_attr >> 16) & 0xFFFF
            if (unix_mode & 0o170000) == 0o120000:
                logging.warning("Entrada symlink ignorada: %s", info.filename)
                continue
            target = destination.joinpath(*member.parts)
            target_resolved = target.resolve()
            if target_resolved != destination_resolved and destination_resolved not in target_resolved.parents:
                raise ValueError(f"Caminho fora da pasta de destino: {info.filename}")
            if target.exists() and not overwrite:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)
            extracted.append(target)
    return extracted


def create_backup(game_dir: Path, label: str = "snapshot") -> Path:
    if not game_dir.is_dir():
        raise FileNotFoundError("Pasta do jogo não encontrada.")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = BACKUP_ROOT / f"{stamp}-{label}"
    backup_dir.mkdir(parents=True, exist_ok=False)
    bepinex = game_dir / "BepInEx"
    if bepinex.exists():
        shutil.copytree(bepinex, backup_dir / "BepInEx")
    for filename in ("winhttp.dll", "doorstop_config.ini", "BepInEx.cfg"):
        source = game_dir / filename
        if source.is_file():
            shutil.copy2(source, backup_dir / filename)
    (backup_dir / "backup-info.json").write_text(
        json.dumps({"game_dir": str(game_dir), "created": stamp, "label": label}, indent=2),
        encoding="utf-8",
    )
    logging.info("Backup criado: %s", backup_dir)
    return backup_dir


def restore_backup(backup_dir: Path, game_dir: Path) -> None:
    if not backup_dir.is_dir() or not game_dir.is_dir():
        raise FileNotFoundError("Backup ou pasta do jogo não encontrado.")
    source_bepinex = backup_dir / "BepInEx"
    if source_bepinex.is_dir():
        shutil.copytree(source_bepinex, game_dir / "BepInEx", dirs_exist_ok=True)
    for filename in ("winhttp.dll", "doorstop_config.ini", "BepInEx.cfg"):
        source = backup_dir / filename
        if source.is_file():
            shutil.copy2(source, game_dir / filename)
    logging.info("Backup restaurado: %s", backup_dir)


def github_latest_release(repo: str) -> dict:
    url = f"{GITHUB_API}/{repo}/releases/latest"
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/vnd.github+json", "User-Agent": f"{APP_NAME}/{APP_VERSION}"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def download_file(url: str, destination: Path, progress: Callable[[int], None]) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"})
    with urllib.request.urlopen(request, timeout=45) as response:
        total = int(response.headers.get("Content-Length", "0") or 0)
        downloaded = 0
        with destination.open("wb") as output:
            while True:
                block = response.read(1024 * 256)
                if not block:
                    break
                output.write(block)
                downloaded += len(block)
                if total > 0:
                    progress(min(100, int(downloaded * 100 / total)))
    progress(100)


def find_release_asset(release: dict, pattern: str) -> dict:
    for asset in release.get("assets", []):
        if re.search(pattern, asset.get("name", ""), re.IGNORECASE):
            return asset
    raise FileNotFoundError(
        f"Nenhum arquivo compatível foi encontrado em {release.get('html_url', 'release oficial')}."
    )


def install_bepinex(game_dir: Path, progress: Callable[[int], None]) -> str:
    release = github_latest_release(BEPINEX_REPO)
    asset = find_release_asset(release, r"bepinex.*x64.*\.zip$")
    with tempfile.TemporaryDirectory(prefix="modmanager-") as temp_dir:
        archive = Path(temp_dir) / asset["name"]
        download_file(asset["browser_download_url"], archive, progress)
        create_backup(game_dir, "before-bepinex")
        extracted = safe_extract_zip(archive, game_dir, overwrite=True)
    if not (game_dir / "BepInEx" / "core" / "BepInEx.dll").exists():
        raise RuntimeError(
            "O pacote foi extraído, mas BepInEx/core/BepInEx.dll não foi localizado. "
            "Confira a compatibilidade do pacote oficial com a versão atual do jogo."
        )
    logging.info("BepInEx instalado a partir de %s (%d arquivos)", release.get("tag_name"), len(extracted))
    return str(release.get("tag_name", "versão desconhecida"))


def install_utilla(game_dir: Path, progress: Callable[[int], None]) -> str:
    if not (game_dir / "BepInEx" / "core" / "BepInEx.dll").exists():
        raise RuntimeError("Instale e execute o BepInEx primeiro.")
    release = github_latest_release(UTILLA_REPO)
    assets = release.get("assets", [])
    zip_assets = [asset for asset in assets if asset.get("name", "").lower().endswith(".zip")]
    dll_assets = [asset for asset in assets if asset.get("name", "").lower().endswith(".dll")]
    asset = zip_assets[0] if zip_assets else (dll_assets[0] if dll_assets else None)
    if not asset:
        raise FileNotFoundError("O release oficial do Utilla não publicou ZIP ou DLL para download.")
    with tempfile.TemporaryDirectory(prefix="modmanager-") as temp_dir:
        downloaded = Path(temp_dir) / asset["name"]
        download_file(asset["browser_download_url"], downloaded, progress)
        create_backup(game_dir, "before-utilla")
        if downloaded.suffix.lower() == ".zip":
            extracted = safe_extract_zip(downloaded, game_dir, overwrite=True)
            if not any(path.suffix.lower() == ".dll" and "utilla" in path.name.lower() for path in extracted):
                raise RuntimeError("O ZIP oficial foi extraído, mas não continha Utilla.dll.")
        else:
            plugins = game_dir / "BepInEx" / "plugins"
            plugins.mkdir(parents=True, exist_ok=True)
            shutil.copy2(downloaded, plugins / "Utilla.dll")
    logging.info("Utilla instalado a partir de %s", release.get("tag_name"))
    return str(release.get("tag_name", "versão desconhecida"))


def get_plugins(game_dir: Path) -> list[tuple[Path, bool]]:
    plugin_dir = game_dir / "BepInEx" / "plugins"
    if not plugin_dir.is_dir():
        return []
    entries: list[tuple[Path, bool]] = []
    for path in sorted(plugin_dir.rglob("*"), key=lambda item: str(item).casefold()):
        if path.is_file() and (path.suffix.lower() == ".dll" or path.name.lower().endswith(".dll.disabled")):
            disabled = path.name.lower().endswith(".dll.disabled")
            entries.append((path, disabled))
    return entries


class ModManagerApp(DnDRoot):
    BG = "#11131B"
    PANEL = "#1A1D2A"
    PANEL_2 = "#222638"
    TEXT = "#F2F3F8"
    MUTED = "#A2A8BD"
    PURPLE = "#8B5CF6"
    BLUE = "#3B82F6"
    GREEN = "#22C55E"
    RED = "#EF4444"

    def __init__(self) -> None:
        super().__init__()
        self.title(f"{APP_NAME} — Gorilla Tag")
        self.geometry("1180x760")
        self.minsize(980, 640)
        self.configure(bg=self.BG)
        self.settings = read_settings()
        self.game_dir: Optional[Path] = None
        self.current_page = "home"
        self.plugin_paths: dict[str, Path] = {}
        self.events: queue.Queue = queue.Queue()
        self.busy = False
        self._configure_style()
        self._build_shell()
        self._refresh_game_path()
        self.show_page("home")
        self.after(120, self._process_events)

    def _configure_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Treeview", background=self.PANEL_2, foreground=self.TEXT,
                        fieldbackground=self.PANEL_2, rowheight=32, borderwidth=0)
        style.configure("Treeview.Heading", background=self.PANEL, foreground=self.MUTED,
                        relief="flat", font=("Segoe UI", 9, "bold"))
        style.map("Treeview", background=[("selected", "#49347A")], foreground=[("selected", "white")])
        style.configure("Horizontal.TProgressbar", troughcolor=self.PANEL_2,
                        background=self.PURPLE, bordercolor=self.PANEL_2, lightcolor=self.PURPLE,
                        darkcolor=self.PURPLE)

    def _build_shell(self) -> None:
        shell = tk.Frame(self, bg=self.BG)
        shell.pack(fill="both", expand=True)
        self.sidebar = tk.Frame(shell, bg="#151824", width=220)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        brand = tk.Frame(self.sidebar, bg="#151824")
        brand.pack(fill="x", padx=22, pady=(28, 34))
        tk.Label(brand, text="◈", fg=self.PURPLE, bg="#151824", font=("Segoe UI Symbol", 27, "bold")).pack(side="left")
        title_box = tk.Frame(brand, bg="#151824")
        title_box.pack(side="left", padx=9)
        tk.Label(title_box, text="MODMANAGER", fg=self.TEXT, bg="#151824", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        tk.Label(title_box, text="GORILLA TAG", fg=self.MUTED, bg="#151824", font=("Segoe UI", 8, "bold")).pack(anchor="w")

        self.nav_buttons: dict[str, tk.Button] = {}
        nav = [("home", "⌂  Início"), ("mods", "▦  Mods"), ("installer", "⬇  Instalador"),
               ("play", "▶  Jogar"), ("settings", "⚙  Configurações")]
        for key, label in nav:
            button = tk.Button(self.sidebar, text=label, command=lambda k=key: self.show_page(k),
                               anchor="w", padx=18, pady=13, bd=0, relief="flat",
                               bg="#151824", fg=self.MUTED, activebackground="#25243A",
                               activeforeground=self.TEXT, font=("Segoe UI", 10, "bold"), cursor="hand2")
            button.pack(fill="x", padx=12, pady=3)
            self.nav_buttons[key] = button
        spacer = tk.Frame(self.sidebar, bg="#151824")
        spacer.pack(fill="both", expand=True)
        tk.Label(self.sidebar, text=f"VERSION {APP_VERSION}", fg="#70778E", bg="#151824",
                 font=("Segoe UI", 8, "bold")).pack(anchor="w", padx=24, pady=(0, 8))
        tk.Label(self.sidebar, text="Plugins carregados pelo BepInEx", fg="#70778E", bg="#151824",
                 font=("Segoe UI", 8), wraplength=170, justify="left").pack(anchor="w", padx=24, pady=(0, 24))

        main = tk.Frame(shell, bg=self.BG)
        main.pack(side="left", fill="both", expand=True)
        self.header = tk.Frame(main, bg=self.BG, height=82)
        self.header.pack(fill="x", padx=30, pady=(22, 5))
        self.header.pack_propagate(False)
        self.page_title = tk.Label(self.header, text="Início", fg=self.TEXT, bg=self.BG,
                                   font=("Segoe UI", 22, "bold"))
        self.page_title.pack(anchor="w")
        self.page_subtitle = tk.Label(self.header, text="Visão geral da instalação do jogo", fg=self.MUTED,
                                      bg=self.BG, font=("Segoe UI", 10))
        self.page_subtitle.pack(anchor="w", pady=(3, 0))
        self.content = tk.Frame(main, bg=self.BG)
        self.content.pack(fill="both", expand=True, padx=30, pady=(10, 18))
        self.status_var = tk.StringVar(value="Pronto")
        footer = tk.Frame(main, bg="#151824", height=34)
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)
        tk.Label(footer, textvariable=self.status_var, fg=self.MUTED, bg="#151824",
                 font=("Segoe UI", 8)).pack(side="left", padx=18, pady=7)

    def _card(self, parent, title: str, value: str, hint: str = "") -> tk.Frame:
        card = tk.Frame(parent, bg=self.PANEL, highlightthickness=1, highlightbackground="#282D40")
        tk.Label(card, text=title.upper(), fg=self.MUTED, bg=self.PANEL,
                 font=("Segoe UI", 8, "bold")).pack(anchor="w", padx=18, pady=(16, 4))
        value_label = tk.Label(card, text=value, fg=self.TEXT, bg=self.PANEL,
                               font=("Segoe UI", 18, "bold"), wraplength=260, justify="left")
        value_label.pack(anchor="w", padx=18)
        if hint:
            tk.Label(card, text=hint, fg=self.MUTED, bg=self.PANEL,
                     font=("Segoe UI", 8), wraplength=260, justify="left").pack(anchor="w", padx=18, pady=(5, 16))
        else:
            tk.Frame(card, bg=self.PANEL, height=16).pack()
        card.value_label = value_label  # type: ignore[attr-defined]
        return card

    def _button(self, parent, text: str, command: Callable, primary: bool = False, danger: bool = False) -> tk.Button:
        bg = self.RED if danger else (self.PURPLE if primary else self.PANEL_2)
        return tk.Button(parent, text=text, command=command, bg=bg, fg="white", activebackground="#6D4BC3",
                         activeforeground="white", bd=0, padx=15, pady=9, cursor="hand2",
                         font=("Segoe UI", 9, "bold"), relief="flat")

    def _section(self, parent, title: str, subtitle: str = "") -> tk.Frame:
        frame = tk.Frame(parent, bg=self.PANEL, highlightthickness=1, highlightbackground="#282D40")
        tk.Label(frame, text=title, fg=self.TEXT, bg=self.PANEL, font=("Segoe UI", 12, "bold")).pack(
            anchor="w", padx=18, pady=(16, 3))
        if subtitle:
            tk.Label(frame, text=subtitle, fg=self.MUTED, bg=self.PANEL,
                     font=("Segoe UI", 9), wraplength=800, justify="left").pack(anchor="w", padx=18, pady=(0, 10))
        return frame

    def _refresh_game_path(self) -> None:
        saved = self.settings.get("game_dir")
        if saved and Path(saved).is_dir() and (Path(saved) / "Gorilla Tag.exe").exists():
            self.game_dir = Path(saved)
        else:
            self.game_dir = detect_gorilla_tag()
            if self.game_dir:
                self.settings["game_dir"] = str(self.game_dir)
                write_settings(self.settings)

    def _require_game(self) -> Optional[Path]:
        if self.game_dir and self.game_dir.is_dir():
            return self.game_dir
        messagebox.showwarning("Jogo não encontrado", "Selecione a pasta do Gorilla Tag nas Configurações.")
        return None

    def show_page(self, page: str) -> None:
        self.current_page = page
        for child in self.content.winfo_children():
            child.destroy()
        for key, button in self.nav_buttons.items():
            button.configure(bg="#30264D" if key == page else "#151824",
                             fg=self.TEXT if key == page else self.MUTED)
        names = {
            "home": ("Início", "Visão geral da instalação do jogo"),
            "mods": ("Gerenciador de mods", "Adicione e organize plugins do BepInEx"),
            "installer": ("Instalador", "Instalação pelos releases oficiais"),
            "play": ("Jogar", "Verifique a instalação e abra o jogo pelo Steam"),
            "settings": ("Configurações", "Pasta do jogo, backups e registros"),
        }
        self.page_title.configure(text=names[page][0])
        self.page_subtitle.configure(text=names[page][1])
        getattr(self, f"_page_{page}")()

    def _page_home(self) -> None:
        top = tk.Frame(self.content, bg=self.BG)
        top.pack(fill="x", pady=(0, 16))
        game = self._card(top, "Gorilla Tag", "Encontrado" if self.game_dir else "Não encontrado",
                          "Steam PCVR" if self.game_dir else "Use a seleção manual nas configurações")
        game.pack(side="left", fill="both", expand=True, padx=(0, 10))
        bepinex_ok = bool(self.game_dir and (self.game_dir / "BepInEx" / "core" / "BepInEx.dll").is_file())
        bepinex_version = self.settings.get("installed_versions", {}).get("BepInEx")
        bepinex_label = f"Instalado · {bepinex_version}" if bepinex_ok and bepinex_version else ("Instalado" if bepinex_ok else "Não instalado")
        bepinex = self._card(top, "BepInEx", bepinex_label,
                             "Carregador de plugins" if bepinex_ok else "Instale pelo menu Instalador")
        bepinex.pack(side="left", fill="both", expand=True, padx=10)
        count = len(get_plugins(self.game_dir)) if self.game_dir else 0
        plugins = self._card(top, "Plugins", str(count), "DLLs ativas e desativadas detectadas")
        plugins.pack(side="left", fill="both", expand=True, padx=(10, 0))

        section = self._section(self.content, "Local da instalação", "O ModManager procura as bibliotecas Steam e os manifestos do aplicativo automaticamente.")
        section.pack(fill="x", pady=(0, 16))
        path_text = str(self.game_dir) if self.game_dir else "Nenhuma pasta detectada"
        tk.Label(section, text=path_text, fg=self.TEXT, bg=self.PANEL, font=("Segoe UI", 10),
                 wraplength=780, justify="left").pack(anchor="w", padx=18, pady=(0, 14))
        row = tk.Frame(section, bg=self.PANEL)
        row.pack(fill="x", padx=18, pady=(0, 16))
        self._button(row, "Atualizar detecção", self._rescan, primary=True).pack(side="left")
        self._button(row, "Abrir pasta do jogo", self._open_game_folder).pack(side="left", padx=8)
        tip = self._section(self.content, "Como os plugins funcionam", "Os arquivos DLL são copiados para BepInEx/plugins. O BepInEx carrega os plugins quando o Gorilla Tag inicia; este aplicativo não injeta DLLs em processos em execução.")
        tip.pack(fill="x")

    def _rescan(self) -> None:
        self.settings.pop("game_dir", None)
        self.game_dir = detect_gorilla_tag()
        if self.game_dir:
            self.settings["game_dir"] = str(self.game_dir)
            write_settings(self.settings)
            self.status_var.set("Gorilla Tag detectado")
        else:
            self.status_var.set("Nenhuma instalação Steam encontrada")
        self.show_page("home")

    def _page_mods(self) -> None:
        game = self._require_game()
        if not game:
            return
        toolbar = tk.Frame(self.content, bg=self.BG)
        toolbar.pack(fill="x", pady=(0, 12))
        self._button(toolbar, "＋ Importar DLL(s)", self._import_dlls, primary=True).pack(side="left")
        self._button(toolbar, "Ativar / Desativar", self._toggle_selected).pack(side="left", padx=8)
        self._button(toolbar, "Remover", self._remove_selected, danger=True).pack(side="left")
        self._button(toolbar, "Abrir plugins", lambda: self._open_path(game / "BepInEx" / "plugins")).pack(side="right")

        panel = self._section(self.content, "Plugins instalados", "Arraste DLLs para a tabela para importá-las. Arquivos com o mesmo nome nunca são substituídos automaticamente.")
        panel.pack(fill="both", expand=True)
        table_wrap = tk.Frame(panel, bg=self.PANEL)
        table_wrap.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        columns = ("name", "state", "folder")
        self.plugin_tree = ttk.Treeview(table_wrap, columns=columns, show="headings", selectmode="browse")
        self.plugin_tree.heading("name", text="ARQUIVO")
        self.plugin_tree.heading("state", text="ESTADO")
        self.plugin_tree.heading("folder", text="LOCAL")
        self.plugin_tree.column("name", width=280)
        self.plugin_tree.column("state", width=120, anchor="center")
        self.plugin_tree.column("folder", width=420)
        scroll = ttk.Scrollbar(table_wrap, orient="vertical", command=self.plugin_tree.yview)
        self.plugin_tree.configure(yscrollcommand=scroll.set)
        self.plugin_tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.plugin_paths = {}
        for index, (path, disabled) in enumerate(get_plugins(game)):
            iid = str(index)
            self.plugin_paths[iid] = path
            relative = str(path.parent.relative_to(game / "BepInEx" / "plugins"))
            self.plugin_tree.insert("", "end", iid=iid,
                                    values=(path.name, "Desativado" if disabled else "Ativo", relative or "plugins"))
        if DnDRoot.dnd_available:
            try:
                self.plugin_tree.drop_target_register(DND_FILES)
                self.plugin_tree.dnd_bind("<<Drop>>", self._on_drop)
            except Exception as exc:
                logging.warning("Drag-and-drop indisponível: %s", exc)

    def _page_installer(self) -> None:
        game = self.game_dir
        bepinex_installed = bool(game and (game / "BepInEx" / "core" / "BepInEx.dll").is_file())
        plugins_dir = (game / "BepInEx" / "plugins") if game else None
        utilla_installed = bool(plugins_dir and plugins_dir.is_dir() and any(plugins_dir.rglob("Utilla.dll")))
        versions = self.settings.get("installed_versions", {})
        for name, version_key, installed, description, action in [
            ("BepInEx x64", "BepInEx", bepinex_installed, "Carregador de plugins para a instalação PCVR.", self._install_bepinex),
            ("Utilla", "Utilla", utilla_installed, "Biblioteca comunitária para recursos e modos do Gorilla Tag.", self._install_utilla),
        ]:
            card = self._section(self.content, name, description)
            card.pack(fill="x", pady=(0, 14))
            row = tk.Frame(card, bg=self.PANEL)
            row.pack(fill="x", padx=18, pady=(0, 16))
            status = f"Instalado · {versions[version_key]}" if installed and versions.get(version_key) else ("Instalado · versão não registrada" if installed else "Não instalado")
            tk.Label(row, text=status, fg=self.GREEN if installed else self.MUTED,
                     bg=self.PANEL, font=("Segoe UI", 9, "bold")).pack(side="left")
            self._button(row, "Instalar / Atualizar", action, primary=True).pack(side="right")
        progress_frame = self._section(self.content, "Progresso", "Os pacotes são obtidos diretamente das páginas oficiais de releases no GitHub.")
        progress_frame.pack(fill="x")
        self.progress = ttk.Progressbar(progress_frame, mode="determinate", maximum=100)
        self.progress.pack(fill="x", padx=18, pady=(0, 8))
        self.progress_label = tk.Label(progress_frame, text="Aguardando", fg=self.MUTED, bg=self.PANEL,
                                       font=("Segoe UI", 8))
        self.progress_label.pack(anchor="w", padx=18, pady=(0, 15))

    def _page_play(self) -> None:
        game = self.game_dir
        exe_ok = bool(game and (game / "Gorilla Tag.exe").is_file())
        bepinex_ok = bool(game and (game / "BepInEx" / "core" / "BepInEx.dll").is_file())
        status = self._section(self.content, "Verificação de prontidão", "O jogo será iniciado pelo protocolo oficial do Steam.")
        status.pack(fill="x", pady=(0, 14))
        for label, ok in (("Executável do Gorilla Tag", exe_ok), ("BepInEx", bepinex_ok)):
            line = tk.Frame(status, bg=self.PANEL)
            line.pack(fill="x", padx=18, pady=5)
            tk.Label(line, text=label, fg=self.TEXT, bg=self.PANEL, font=("Segoe UI", 10)).pack(side="left")
            tk.Label(line, text="OK" if ok else "Pendente", fg=self.GREEN if ok else self.RED,
                     bg=self.PANEL, font=("Segoe UI", 9, "bold")).pack(side="right")
        row = tk.Frame(status, bg=self.PANEL)
        row.pack(fill="x", padx=18, pady=(15, 18))
        self._button(row, "▶  Iniciar Gorilla Tag no Steam", self._launch_game, primary=True).pack(side="left")
        if not bepinex_ok:
            tk.Label(self.content, text="Nota: sem BepInEx, os plugins não serão carregados.", fg=self.MUTED,
                     bg=self.BG, font=("Segoe UI", 9)).pack(anchor="w")

    def _page_settings(self) -> None:
        panel = self._section(self.content, "Diretório do jogo", "A detecção automática pode ser substituída por uma seleção manual.")
        panel.pack(fill="x", pady=(0, 14))
        self.path_var = tk.StringVar(value=str(self.game_dir) if self.game_dir else "")
        entry = tk.Entry(panel, textvariable=self.path_var, bg=self.PANEL_2, fg=self.TEXT, insertbackground=self.TEXT,
                         relief="flat", font=("Segoe UI", 9))
        entry.pack(fill="x", padx=18, pady=(0, 10), ipady=8)
        row = tk.Frame(panel, bg=self.PANEL)
        row.pack(fill="x", padx=18, pady=(0, 16))
        self._button(row, "Selecionar pasta", self._choose_game_dir, primary=True).pack(side="left")
        self._button(row, "Salvar caminho", self._save_game_dir).pack(side="left", padx=8)

        backup_panel = self._section(self.content, "Backups", f"Backups automáticos guardados em: {BACKUP_ROOT}")
        backup_panel.pack(fill="both", expand=True)
        list_wrap = tk.Frame(backup_panel, bg=self.PANEL)
        list_wrap.pack(fill="both", expand=True, padx=18, pady=(0, 10))
        self.backup_list = tk.Listbox(list_wrap, bg=self.PANEL_2, fg=self.TEXT, selectbackground="#49347A",
                                      relief="flat", height=7, font=("Segoe UI", 9))
        self.backup_list.pack(fill="both", expand=True)
        self.backup_paths: list[Path] = []
        self._refresh_backups()
        buttons = tk.Frame(backup_panel, bg=self.PANEL)
        buttons.pack(fill="x", padx=18, pady=(0, 16))
        self._button(buttons, "Restaurar selecionado", self._restore_selected, primary=True).pack(side="left")
        self._button(buttons, "Abrir backups", lambda: self._open_path(BACKUP_ROOT)).pack(side="left", padx=8)
        self._button(buttons, "Abrir logs", lambda: self._open_path(LOG_ROOT)).pack(side="right")

    def _refresh_backups(self) -> None:
        if not hasattr(self, "backup_list"):
            return
        self.backup_list.delete(0, tk.END)
        self.backup_paths = sorted([p for p in BACKUP_ROOT.iterdir() if p.is_dir()], reverse=True)
        for path in self.backup_paths:
            self.backup_list.insert(tk.END, path.name)

    def _choose_game_dir(self) -> None:
        selected = filedialog.askdirectory(title="Selecione a pasta do Gorilla Tag")
        if selected:
            self.path_var.set(selected)

    def _save_game_dir(self) -> None:
        path = Path(self.path_var.get()).expanduser()
        if not path.is_dir() or not (path / "Gorilla Tag.exe").is_file():
            messagebox.showerror("Pasta inválida", "Selecione a pasta que contém Gorilla Tag.exe.")
            return
        self.game_dir = path
        self.settings["game_dir"] = str(path)
        write_settings(self.settings)
        self.status_var.set("Diretório salvo")
        self.show_page("settings")

    def _selected_plugin(self) -> Optional[Path]:
        selected = self.plugin_tree.selection() if hasattr(self, "plugin_tree") else ()
        if not selected:
            messagebox.showinfo("Selecione um plugin", "Selecione um plugin na lista primeiro.")
            return None
        return self.plugin_paths.get(selected[0])

    def _import_dlls(self) -> None:
        files = filedialog.askopenfilenames(title="Escolha DLL(s) de plugin", filetypes=[("Bibliotecas DLL", "*.dll")])
        if files:
            self._copy_plugins([Path(item) for item in files])

    def _on_drop(self, event) -> None:
        try:
            files = [Path(item) for item in self.tk.splitlist(event.data)]
            self._copy_plugins(files)
        except Exception as exc:
            messagebox.showerror("Falha ao importar", str(exc))

    def _copy_plugins(self, sources: list[Path]) -> None:
        game = self._require_game()
        if not game:
            return
        target_dir = game / "BepInEx" / "plugins"
        target_dir.mkdir(parents=True, exist_ok=True)
        copied, skipped = 0, []
        for source in sources:
            if not source.is_file() or source.suffix.lower() != ".dll":
                skipped.append(source.name)
                continue
            target = target_dir / source.name
            if target.exists() or target.with_name(target.name + ".disabled").exists():
                skipped.append(f"{source.name} (já existe)")
                continue
            shutil.copy2(source, target)
            copied += 1
            logging.info("Plugin importado: %s", target)
        self.status_var.set(f"{copied} plugin(s) importado(s)")
        detail = f"{copied} DLL(s) importada(s)."
        if skipped:
            detail += "\nIgnorados: " + ", ".join(skipped[:8])
        messagebox.showinfo("Importação concluída", detail)
        self.show_page("mods")

    def _toggle_selected(self) -> None:
        path = self._selected_plugin()
        if not path:
            return
        try:
            if path.name.lower().endswith(".dll.disabled"):
                target = path.with_name(path.name[:-9])
            else:
                target = path.with_name(path.name + ".disabled")
            if target.exists():
                messagebox.showerror("Nome em uso", f"O destino já existe: {target.name}")
                return
            path.rename(target)
            logging.info("Estado do plugin alterado: %s -> %s", path, target)
            self.show_page("mods")
        except OSError as exc:
            messagebox.showerror("Falha", str(exc))

    def _remove_selected(self) -> None:
        path = self._selected_plugin()
        if not path:
            return
        if not messagebox.askyesno("Remover plugin", f"Criar uma cópia de segurança e remover {path.name}?"):
            return
        try:
            backup_dir = BACKUP_ROOT / (datetime.now().strftime("%Y%m%d-%H%M%S") + "-removed-plugin")
            backup_dir.mkdir(parents=True, exist_ok=False)
            shutil.copy2(path, backup_dir / path.name)
            path.unlink()
            logging.info("Plugin removido após backup: %s", path)
            messagebox.showinfo("Removido", f"O plugin foi removido. Backup: {backup_dir.name}")
            self.show_page("mods")
        except OSError as exc:
            messagebox.showerror("Falha ao remover", str(exc))

    def _install_bepinex(self) -> None:
        game = self._require_game()
        if not game or self.busy:
            return
        already = (game / "BepInEx" / "core" / "BepInEx.dll").exists()
        prompt = "BepInEx já existe. Um backup será criado antes da atualização. Continuar?" if already else "Instalar BepInEx x64 oficial nesta pasta?"
        if not messagebox.askyesno("Instalar BepInEx", prompt):
            return
        self.progress.configure(value=0)
        self._run_async(lambda: install_bepinex(game, self._report_progress),
                        lambda version: self._installer_done(version, "BepInEx"), "Baixando BepInEx...")

    def _install_utilla(self) -> None:
        game = self._require_game()
        if not game or self.busy:
            return
        if not messagebox.askyesno("Instalar Utilla", "Baixar o release oficial do Utilla e instalá-lo nesta pasta?"):
            return
        self.progress.configure(value=0)
        self._run_async(lambda: install_utilla(game, self._report_progress),
                        lambda version: self._installer_done(version, "Utilla"), "Baixando Utilla...")

    def _report_progress(self, value: int) -> None:
        self.events.put(("progress", value))

    def _installer_done(self, version: str, component: str) -> None:
        versions = self.settings.setdefault("installed_versions", {})
        versions[component] = version
        write_settings(self.settings)
        try:
            if self.progress_label.winfo_exists():
                self.progress_label.configure(text=f"Concluído: {version}")
            if self.progress.winfo_exists():
                self.progress.configure(value=100)
        except tk.TclError:
            pass
        self.status_var.set(f"Instalação concluída: {component} {version}")
        messagebox.showinfo("Instalação concluída", f"{component} instalado. Versão/release: {version}")
        self.show_page("installer")

    def _run_async(self, task: Callable, on_success: Callable, status: str) -> None:
        if self.busy:
            return
        self.busy = True
        self.status_var.set(status)

        def worker() -> None:
            try:
                result = task()
                self.events.put(("success", (on_success, result)))
            except Exception as exc:
                logging.exception("Operação em segundo plano falhou")
                self.events.put(("error", str(exc)))
            finally:
                self.events.put(("finished", None))

        threading.Thread(target=worker, daemon=True).start()

    def _process_events(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "progress":
                    try:
                        if hasattr(self, "progress") and self.progress.winfo_exists():
                            self.progress.configure(value=payload)
                        if hasattr(self, "progress_label") and self.progress_label.winfo_exists():
                            self.progress_label.configure(text=f"Download: {payload}%")
                    except tk.TclError:
                        pass
                elif kind == "success":
                    callback, result = payload
                    callback(result)
                elif kind == "error":
                    self.status_var.set("Operação falhou")
                    messagebox.showerror("Erro", str(payload))
                elif kind == "finished":
                    self.busy = False
        except queue.Empty:
            pass
        self.after(120, self._process_events)

    def _restore_selected(self) -> None:
        game = self._require_game()
        if not game:
            return
        selected = self.backup_list.curselection() if hasattr(self, "backup_list") else ()
        if not selected:
            messagebox.showinfo("Selecione um backup", "Escolha um backup na lista.")
            return
        backup = self.backup_paths[selected[0]]
        if not messagebox.askyesno("Restaurar backup", f"Restaurar {backup.name}? Os arquivos do backup serão copiados sobre os atuais."):
            return
        try:
            create_backup(game, "before-restore")
            restore_backup(backup, game)
            messagebox.showinfo("Restauração concluída", "Os arquivos do backup foram restaurados.")
            self.show_page("settings")
        except Exception as exc:
            messagebox.showerror("Falha na restauração", str(exc))

    def _launch_game(self) -> None:
        game = self._require_game()
        if not game:
            return
        if not (game / "Gorilla Tag.exe").is_file():
            messagebox.showerror("Instalação inválida", "Gorilla Tag.exe não foi encontrado na pasta selecionada.")
            return
        try:
            if os.name == "nt":
                os.startfile(f"steam://run/{GORILLA_TAG_APP_ID}")  # type: ignore[attr-defined]
            else:
                import webbrowser
                webbrowser.open(f"steam://run/{GORILLA_TAG_APP_ID}")
            self.status_var.set("Solicitação de inicialização enviada ao Steam")
        except Exception as exc:
            messagebox.showerror("Não foi possível iniciar", str(exc))

    def _open_game_folder(self) -> None:
        if self.game_dir:
            self._open_path(self.game_dir)
        else:
            messagebox.showinfo("Pasta não definida", "Selecione a pasta do jogo nas Configurações.")

    @staticmethod
    def _open_path(path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True) if path == BACKUP_ROOT or path == LOG_ROOT else None
        try:
            if os.name == "nt":
                os.startfile(str(path))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as exc:
            messagebox.showerror("Não foi possível abrir a pasta", str(exc))


def main() -> None:
    try:
        app = ModManagerApp()
        app.mainloop()
    except Exception:
        logging.exception("Falha fatal ao iniciar o ModManager")
        raise


if __name__ == "__main__":
    main()
