#!/usr/bin/env python3
r"""
Creepy 2.0 - geolocation OSINT tool, single-file build.

Target: Windows 11, CPython 3.10+, PySide6 (Qt 6), VS / VS Code.

pip install PySide6 requests
python creepy.py

Everything (UI, models, storage, plugin host, map) lives in this one file.
Built-in plugins: Manual Coordinates, OpenStreetMap/Nominatim, Wikipedia, Flickr.
External plugins: drop a .py file into ./plugins defining InputPlugin subclasses.

Data (projects, logs, config, temp map) is written next to the script, or to
%LOCALAPPDATA%\Creepy when the script folder is read-only.
"""

from __future__ import annotations

import configparser
import csv
import ctypes
import datetime as dt
import hashlib
import html
import importlib.util
import json
import logging
import math
import os
import re
import sys
import traceback
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from PySide6.QtCore import (
    QDate,
    QObject,
    QSettings,
    QSize,
    Qt,
    QThread,
    QTime,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QKeySequence,
)
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import (
    QWebEnginePage,
    QWebEngineProfile,
    QWebEngineSettings,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QTimeEdit,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

APP_NAME = "Creepy"
APP_VERSION = "2.0.0"
PROJECT_URL = "https://github.com/ilektrojohn/creepy"
ISSUES_URL = "https://github.com/ilektrojohn/creepy/issues"
VERSION_URL = "https://www.geocreepy.com/version.html"
USER_AGENT = f"Creepy/{APP_VERSION} (+{PROJECT_URL})"
HAVE_REQUESTS = requests is not None


# --- filesystem

def _app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _data_dir(base: Path) -> Path:
    try:
        probe = base / ".write_test"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        return base
    except OSError:
        fallback = Path(os.environ.get("LOCALAPPDATA", Path.home())) / APP_NAME
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


BASE_DIR = _app_dir()
DATA_DIR = _data_dir(BASE_DIR)
PROJECTS_DIR = DATA_DIR / "projects"
CONFIG_DIR = DATA_DIR / "config"
LOG_DIR = DATA_DIR / "logs"
TEMP_DIR = DATA_DIR / "temp"
PLUGINS_DIR = DATA_DIR / "plugins"
MAP_HTML_PATH = TEMP_DIR / "map.html"

for _d in (PROJECTS_DIR, CONFIG_DIR, LOG_DIR, TEMP_DIR, PLUGINS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# --- logging

logger = logging.getLogger("creepy")
logger.setLevel(logging.DEBUG)
_handler = logging.FileHandler(LOG_DIR / "creepy.log", encoding="utf-8")
_handler.setFormatter(
    logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
)
logger.addHandler(_handler)


def log_uncaught(exc_type, exc_value, exc_tb):
    text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    logger.error("Unhandled exception:\n%s", text)
    sys.stderr.write(text)
    sys.stderr.flush()


sys.excepthook = log_uncaught


# --- helpers

def http_get(
    url: str,
    params: dict | None = None,
    headers: dict | None = None,
    timeout: int = 25,
    expect_json: bool = True,
) -> Any:
    """GET with a proper UA, requests when available, urllib otherwise."""
    hdrs = {"User-Agent": USER_AGENT, "Accept-Language": "en"}
    if headers:
        hdrs.update(headers)
    if HAVE_REQUESTS:
        resp = requests.get(url, params=params, headers=hdrs, timeout=timeout)
        resp.raise_for_status()
        return resp.json() if expect_json else resp.text
    full = url + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(full, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return json.loads(raw) if expect_json else raw


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def make_infowindow(title: str, rows: list[tuple[str, str]]) -> str:
    parts = [f"<b>{html.escape(title)}</b>"]
    for key, value in rows:
        if value:
            parts.append(f"<div>{html.escape(key)}: {html.escape(str(value))}</div>")
    return "<div style='font-size:12px'>" + "".join(parts) + "</div>"


def version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", text)[:4])


# --- models

@dataclass
class Location:
    plugin: str
    datetime: dt.datetime
    latitude: float
    longitude: float
    context: str = ""
    infowindow: str = ""
    shortName: str = ""
    visible: bool = True
    id: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            blob = (
                f"{self.plugin}|{self.latitude:.7f}|{self.longitude:.7f}|"
                f"{self.datetime}|{self.shortName}"
            )
            self.id = hashlib.sha1(blob.encode("utf-8", "replace")).hexdigest()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "plugin": self.plugin,
            "datetime": self.datetime.isoformat(),
            "latitude": self.latitude,
            "longitude": self.longitude,
            "context": self.context,
            "infowindow": self.infowindow,
            "shortName": self.shortName,
            "visible": self.visible,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Location:
        return cls(
            plugin=data.get("plugin", ""),
            datetime=dt.datetime.fromisoformat(data["datetime"]),
            latitude=float(data["latitude"]),
            longitude=float(data["longitude"]),
            context=data.get("context", ""),
            infowindow=data.get("infowindow", ""),
            shortName=data.get("shortName", ""),
            visible=bool(data.get("visible", True)),
            id=data.get("id", ""),
        )


@dataclass
class Project:
    projectName: str = "Untitled"
    projectKeywords: list[str] = field(default_factory=list)
    projectDescription: str = ""
    enabledPlugins: list[dict] = field(default_factory=list)
    selectedTargets: list[dict] = field(default_factory=list)
    locations: list[Location] = field(default_factory=list)
    dateCreated: dt.datetime = field(default_factory=dt.datetime.now)
    dateEdited: dt.datetime = field(default_factory=dt.datetime.now)
    isAnalysisRunning: bool = False

    @property
    def file_stem(self) -> str:
        safe = re.sub(r"[^\w\-.]+", "_", self.projectName).strip() or "project"
        return safe

    def path(self) -> Path:
        return PROJECTS_DIR / f"{self.file_stem}.json"

    def to_dict(self) -> dict:
        return {
            "version": 2,
            "projectName": self.projectName,
            "projectKeywords": self.projectKeywords,
            "projectDescription": self.projectDescription,
            "enabledPlugins": self.enabledPlugins,
            "selectedTargets": self.selectedTargets,
            "locations": [l.to_dict() for l in self.locations],
            "dateCreated": self.dateCreated.isoformat(),
            "dateEdited": self.dateEdited.isoformat(),
        }

    @classmethod
    def from_dict(cls, data: dict) -> Project:
        return cls(
            projectName=data.get("projectName", "Untitled"),
            projectKeywords=data.get("projectKeywords", []),
            projectDescription=data.get("projectDescription", ""),
            enabledPlugins=data.get("enabledPlugins", []),
            selectedTargets=data.get("selectedTargets", []),
            locations=[Location.from_dict(d) for d in data.get("locations", [])],
            dateCreated=dt.datetime.fromisoformat(
                data.get("dateCreated", dt.datetime.now().isoformat())
            ),
            dateEdited=dt.datetime.fromisoformat(
                data.get("dateEdited", dt.datetime.now().isoformat())
            ),
        )

    def save(self) -> None:
        self.dateEdited = dt.datetime.now()
        self.path().write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def delete(self) -> None:
        try:
            self.path().unlink(missing_ok=True)
        except OSError:
            logger.exception("Could not delete project file")


def load_all_projects() -> list[Project]:
    projects = []
    for path in sorted(PROJECTS_DIR.glob("*.json")):
        try:
            projects.append(
                Project.from_dict(json.loads(path.read_text(encoding="utf-8")))
            )
        except Exception:
            logger.exception("Skipping unreadable project %s", path.name)
    return projects


# --- config

class ConfigManager:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.cp = configparser.ConfigParser(interpolation=None)
        if path.exists():
            try:
                self.cp.read(path, encoding="utf-8")
            except Exception:
                logger.exception("Bad config file, starting fresh")

    def save(self) -> None:
        with self.path.open("w", encoding="utf-8") as fh:
            self.cp.write(fh)

    def ensure_plugin(
        self,
        name: str,
        str_defaults: dict | None,
        bool_defaults: dict | None,
    ) -> None:
        if not self.cp.has_section(name):
            self.cp.add_section(name)
        for key, value in (str_defaults or {}).items():
            full = f"string_options.{key}"
            if not self.cp.has_option(name, full):
                self.cp.set(name, full, str(value))
        for key, value in (bool_defaults or {}).items():
            full = f"boolean_options.{key}"
            if not self.cp.has_option(name, full):
                self.cp.set(name, full, str(bool(value)).lower())
        self.save()

    def get_section(self, plugin: str, section: str) -> dict | None:
        if not self.cp.has_section(plugin):
            return None
        prefix = f"{section}."
        data = {
            k[len(prefix) :]: v
            for k, v in self.cp.items(plugin)
            if k.startswith(prefix)
        }
        return data or None

    def set_value(self, plugin: str, section: str, key: str, value: str) -> None:
        if not self.cp.has_section(plugin):
            self.cp.add_section(plugin)
        self.cp.set(plugin, f"{section}.{key}", str(value))

    def get(self, plugin: str, key: str, fallback: str = "") -> str:
        return self.cp.get(plugin, key, fallback=fallback)


CONFIG = ConfigManager(CONFIG_DIR / "plugins.ini")


# --- plugins

class InputPlugin:
    """Base class. Subclasses set `name`/`label` and implement the two searches."""

    name = "base"
    label = "Base"
    description = ""
    hasWizard = False
    defaults_string: ClassVar[dict[str, str]] = {}
    defaults_bool: ClassVar[dict[str, str]] = {}

    def __init__(self, manager: PluginManager) -> None:
        self.manager = manager

    # config access ---
    def option(self, key: str, default: str = "") -> str:
        return CONFIG.get(self.name, f"string_options.{key}", default)

    def bool_option(self, key: str, default: bool = False) -> bool:
        raw = CONFIG.get(
            self.name, f"boolean_options.{key}", str(default)
        ).lower()
        return raw in ("1", "true", "yes", "on")

    def readConfiguration(self, section: str = "string_options") -> tuple[bool, dict]:
        data = CONFIG.get_section(self.name, section)
        return (True, data) if data else (False, {})

    def getLabelForKey(self, key: str) -> str:
        return key.replace("_", " ").strip().capitalize()

    def isConfigured(self) -> bool:
        return True

    def checkConfiguration(self) -> tuple[bool, str]:
        return True, "Configuration looks usable."

    # work ---
    def searchForTargets(self, query: str, options: dict) -> list[dict]:
        return []

    def returnLocations(self, target: dict, options: dict) -> list[dict]:
        return []

    def runConfigWizard(self) -> None:
        QMessageBox.information(
            None, self.label, "This plugin has no configuration wizard."
        )


class ManualCoordinatesPlugin(InputPlugin):
    name = "manual_coordinates"
    label = "Manual Coordinates"
    description = "Paste 'lat,lon[,label]' pairs separated by ';' or newlines."

    def searchForTargets(self, query: str, options: dict) -> list[dict]:
        targets = []
        for token in re.split(r"[;\n]+", query):
            token = token.strip()
            if not token:
                continue
            m = re.match(
                r"^(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*(?:;\s*(.+))?$",
                token,
            )
            if not m:
                continue
            lat, lon = float(m.group(1)), float(m.group(2))
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            label = (m.group(3) or f"{lat:.5f}, {lon:.5f}").strip()
            targets.append(
                {
                    "pluginName": self.name,
                    "targetName": label,
                    "latitude": lat,
                    "longitude": lon,
                }
            )
        return targets

    def returnLocations(self, target: dict, options: dict) -> list[dict]:
        name = target.get("targetName", "Manual coordinate")
        return [
            {
                "plugin": self.label,
                "date": dt.datetime.now(),
                "lat": target["latitude"],
                "lon": target["longitude"],
                "shortName": name,
                "context": (
                    f"Manually supplied coordinate: {target['latitude']:.6f}, "
                    f"{target['longitude']:.6f}"
                ),
                "infowindow": make_infowindow(
                    name,
                    [
                        (
                            "Coordinates",
                            f"{target['latitude']:.6f}, {target['longitude']:.6f}",
                        )
                    ],
                ),
            }
        ]


class NominatimPlugin(InputPlugin):
    name = "nominatim"
    label = "OpenStreetMap (Nominatim)"
    description = "Geocode place names and addresses through the OSM Nominatim API."
    defaults_string: ClassVar[dict[str, str]] = {
        "contact_email": "",
        "max_results": "5",
        "country_code": "",
    }

    def searchForTargets(self, query: str, options: dict) -> list[dict]:
        limit = str(options.get("max_results") or self.option("max_results", "5"))
        params = {
            "q": query,
            "format": "jsonv2",
            "limit": limit,
            "addressdetails": 1,
        }
        cc = self.option("country_code").strip()
        if cc:
            params["countrycodes"] = cc
        email = self.option("contact_email").strip()
        if email:
            params["email"] = email
        data = http_get("https://nominatim.openstreetmap.org/search", params=params)
        targets = []
        for item in data:
            targets.append(
                {
                    "pluginName": self.name,
                    "targetName": (
                        item.get("name") or item.get("display_name", "Location")
                    )[:60],
                    "displayName": item.get("display_name", ""),
                    "placeType": item.get("type", ""),
                    "latitude": float(item["lat"]),
                    "longitude": float(item["lon"]),
                }
            )
        return targets

    def returnLocations(self, target: dict, options: dict) -> list[dict]:
        title = target.get("targetName", "Location")
        display = target.get("displayName", "")
        return [
            {
                "plugin": self.label,
                "date": dt.datetime.now(),
                "lat": target["latitude"],
                "lon": target["longitude"],
                "shortName": title,
                "context": f"{title} ({target.get('placeType', 'place')})\n{display}",
                "infowindow": make_infowindow(
                    title,
                    [
                        ("Type", target.get("placeType", "")),
                        ("Address", display),
                        (
                            "Coordinates",
                            f"{target['latitude']:.6f}, {target['longitude']:.6f}",
                        ),
                    ],
                ),
            }
        ]


class WikipediaPlugin(InputPlugin):
    name = "wikipedia"
    label = "Wikipedia"
    description = "Find geotagged Wikipedia articles matching the keywords."
    defaults_string: ClassVar[dict[str, str]] = {
        "language": "en",
        "max_results": "10",
    }

    def searchForTargets(self, query: str, options: dict) -> list[dict]:
        lang = (self.option("language", "en") or "en").strip()
        limit = str(options.get("max_results") or self.option("max_results", "10"))
        params = {
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrsearch": query,
            "gsrlimit": limit,
            "prop": "coordinates|extracts",
            "exintro": 1,
            "explaintext": 1,
            "exchars": 400,
            "exlimit": "max",
        }
        data = http_get(f"https://{lang}.wikipedia.org/w/api.php", params=params)
        pages = (data.get("query") or {}).get("pages") or {}
        targets = []
        for page in pages.values():
            coords = page.get("coordinates") or []
            if not coords:
                continue
            targets.append(
                {
                    "pluginName": self.name,
                    "targetName": page.get("title", "Article"),
                    "latitude": float(coords[0]["lat"]),
                    "longitude": float(coords[0]["lon"]),
                    "extract": (page.get("extract") or "")[:400],
                    "url": (
                        f"https://{lang}.wikipedia.org/"
                        f"?curid={page.get('pageid', '')}"
                    ),
                }
            )
        return targets

    def returnLocations(self, target: dict, options: dict) -> list[dict]:
        title = target.get("targetName", "Article")
        return [
            {
                "plugin": self.label,
                "date": dt.datetime.now(),
                "lat": target["latitude"],
                "lon": target["longitude"],
                "shortName": title,
                "context": (
                    f"{title}\n{target.get('extract', '')}\n"
                    f"{target.get('url', '')}"
                ).strip(),
                "infowindow": make_infowindow(
                    title,
                    [
                        ("Excerpt", target.get("extract", "")[:220]),
                        ("URL", target.get("url", "")),
                    ],
                ),
            }
        ]


class FlickrPlugin(InputPlugin):
    name = "flickr"
    label = "Flickr"
    description = (
        "Geotagged public photos. Needs a free Flickr API key in the plugin config."
    )
    defaults_string: ClassVar[dict[str, str]] = {
        "api_key": "",
        "max_results": "20",
    }

    def isConfigured(self) -> bool:
        return bool(self.option("api_key").strip())

    def checkConfiguration(self) -> tuple[bool, str]:
        if not self.isConfigured():
            return False, "No API key set. Get one at flickr.com/services/apps/create."
        return True, "API key present."

    def searchForTargets(self, query: str, options: dict) -> list[dict]:
        key = self.option("api_key").strip()
        if not key:
            return []
        limit = str(options.get("max_results") or self.option("max_results", "20"))
        params = {
            "method": "flickr.photos.search",
            "api_key": key,
            "format": "json",
            "nojsoncallback": 1,
            "text": query,
            "has_geo": 1,
            "per_page": limit,
            "extras": "geo,url_m,date_taken,owner_name,description",
        }
        data = http_get("https://api.flickr.com/services/rest/", params=params)
        targets = []
        for photo in (data.get("photos") or {}).get("photo") or []:
            if photo.get("latitude") in (None, "0"):
                continue
            targets.append(
                {
                    "pluginName": self.name,
                    "targetName": photo.get("title") or "Flickr photo",
                    "latitude": float(photo["latitude"]),
                    "longitude": float(photo["longitude"]),
                    "taken": photo.get("datetaken", ""),
                    "owner": photo.get("ownername", ""),
                    "page": photo.get("url_m")
                    or f"https://flickr.com/photo.gne?id={photo.get('id')}",
                    "description": (photo.get("description") or {}).get(
                        "_content", ""
                    )[:300],
                }
            )
        return targets

    def returnLocations(self, target: dict, options: dict) -> list[dict]:
        try:
            when = dt.datetime.strptime(
                target.get("taken", ""), "%Y-%m-%d %H:%M:%S"
            )
        except ValueError:
            when = dt.datetime.now()
        title = target.get("targetName", "Flickr photo")
        return [
            {
                "plugin": self.label,
                "date": when,
                "lat": target["latitude"],
                "lon": target["longitude"],
                "shortName": title,
                "context": (
                    f"{title}\nBy {target.get('owner', '?')} "
                    f"on {target.get('taken', '?')}\n"
                    f"{target.get('description', '')}\n{target.get('page', '')}"
                ).strip(),
                "infowindow": make_infowindow(
                    title,
                    [
                        ("Owner", target.get("owner", "")),
                        ("Taken", target.get("taken", "")),
                        ("Description", target.get("description", "")[:200]),
                        ("Page", target.get("page", "")),
                    ],
                ),
            }
        ]


BUILTIN_PLUGINS = (
    ManualCoordinatesPlugin,
    NominatimPlugin,
    WikipediaPlugin,
    FlickrPlugin,
)


class PluginManager:
    def __init__(self) -> None:
        self.plugins: dict[str, InputPlugin] = {}
        for cls in BUILTIN_PLUGINS:
            self.register(cls)
        self.load_external()

    def register(self, cls: type[InputPlugin]) -> None:
        try:
            instance = cls(self)
        except Exception:
            logger.exception("Could not instantiate plugin %s", cls)
            return
        CONFIG.ensure_plugin(
            instance.name, cls.defaults_string, cls.defaults_bool
        )
        self.plugins[instance.name] = instance

    def load_external(self) -> None:
        for path in sorted(PLUGINS_DIR.glob("*.py")):
            if path.name.startswith("_"):
                continue
            try:
                spec = importlib.util.spec_from_file_location(
                    f"creepy_plugin_{path.stem}", path
                )
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)  # type: ignore[union-attr]
                for obj in vars(module).values():
                    if (
                        isinstance(obj, type)
                        and issubclass(obj, InputPlugin)
                        and obj not in (InputPlugin, *BUILTIN_PLUGINS)
                    ):
                        self.register(obj)
            except Exception:
                logger.exception("Failed loading plugin file %s", path.name)

    def get(self, name: str) -> InputPlugin | None:
        return self.plugins.get(name)

    def all(self) -> list[InputPlugin]:
        return sorted(self.plugins.values(), key=lambda p: p.label.lower())


PLUGIN_MANAGER = PluginManager()


# --- map assets

MAP_HTML = r"""<!DOCTYPE html>
<html><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<title>Creepy map</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"/>
<link rel="stylesheet"
href="https://unpkg.com/leaflet.markercluster@1.5.3/dist/MarkerCluster.css"/>
<link rel="stylesheet"
href="https://unpkg.com/leaflet.markercluster@1.5.3/dist/MarkerCluster.Default.css"/>
<style>html,body,#map{height:100%;margin:0;background:#20232a}</style>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script
src="https://unpkg.com/leaflet.markercluster@1.5.3/dist/leaflet.markercluster.js">
</script>
<script src="https://unpkg.com/leaflet.heat@0.2.0/dist/leaflet-heat.js"></script>
<script src="qrc:///qtwebchannel/qwebchannel.js"></script>
</head><body><div id="map"></div>
<script>
var map = L.map('map', {worldCopyJump:true}).setView([20, 0], 2);
L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',
    {maxZoom:19, attribution:'&copy; OpenStreetMap contributors'}).addTo(map);
var icon = L.icon({
    iconUrl:'https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon.png',
    iconRetinaUrl:'https://unpkg.com/leaflet@1.9.4/dist/images/marker-icon-2x.png',
    shadowUrl:'https://unpkg.com/leaflet@1.9.4/dist/images/marker-shadow.png',
    iconSize:[25,41], iconAnchor:[12,41], popupAnchor:[1,-34], shadowSize:[41,41]});
var cluster = L.markerClusterGroup({disableClusteringAtZoom:17,
    spiderfyOnMaxZoom:true});
map.addLayer(cluster);
var heat = null, markersVisible = true, pickMode = false, bridge = null;
function addMarker(lat, lon, htmlText){
    var m = L.marker([lat, lon], {icon:icon});
    m.bindPopup(htmlText, {maxWidth:380}); cluster.addLayer(m); }
function clearMarkers(){ cluster.clearLayers(); }
function centerMap(lat, lon){ map.setView([lat, lon]); }
function setZoom(z){ map.setZoom(z); }
function showMarkers(){ if(!markersVisible){ map.addLayer(cluster); markersVisible = true; } }
function hideMarkers(){ if(markersVisible){ map.removeLayer(cluster); markersVisible = false; } }
function showHeatmap(json){ hideHeatmap(); heat = L.heatLayer(JSON.parse(json),
    {radius:22, blur:18}).addTo(map); }
function hideHeatmap(){ if(heat){ map.removeLayer(heat); heat = null; } }
function enablePick(){ pickMode = true; map.getContainer().style.cursor = 'crosshair'; }
function showPick(lat, lon){
    if(window.pickMarker){ map.removeLayer(window.pickMarker); }
    window.pickMarker = L.marker([lat, lon], {icon:icon}).addTo(map); map.setView([lat, lon]); }
map.on('click', function(e){ if(pickMode && bridge){ bridge.picked(e.latlng.lat, e.latlng.lng); } });
new QWebChannel(qt.webChannelTransport, function(ch){ bridge = ch.objects.bridge; });
</script></body></html>
"""


def write_map_html() -> None:
    MAP_HTML_PATH.write_text(MAP_HTML, encoding="utf-8")


# --- map plumbing

class MapPage(QWebEnginePage):
    def javaScriptConsoleMessage(self, level, message, line, source):
        logger.debug("JS %s:%s %s", source, line, message)


def make_profile(parent: QObject) -> QWebEngineProfile:
    profile = QWebEngineProfile("creepy", parent)
    profile.setCachePath(str(TEMP_DIR / "cache"))
    profile.setPersistentStoragePath(str(TEMP_DIR / "storage"))
    return profile


def configure_view(view: QWebEngineView) -> None:
    settings = view.settings()
    settings.setAttribute(
        QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True
    )
    settings.setAttribute(
        QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True
    )
    settings.setAttribute(
        QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True
    )
    settings.setAttribute(
        QWebEngineSettings.WebAttribute.ScrollAnimatorEnabled, True
    )


class MapView(QWebEngineView):
    """Web view that queues JS calls until the document is ready."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._profile = make_profile(self)
        self._page = MapPage(self._profile, self)
        self.setPage(self._page)
        configure_view(self)
        self.ready = False
        self._pending: list[str] = []
        self._page.loadFinished.connect(self._on_loaded)
        self._page.setUrl(QUrl.fromLocalFile(str(MAP_HTML_PATH)))

    def _on_loaded(self, ok: bool) -> None:
        self.ready = bool(ok)
        if ok:
            for code in self._pending:
                self._page.runJavaScript(code)
            self._pending.clear()

    def js(self, code: str) -> None:
        if self.ready:
            self._page.runJavaScript(code)
        else:
            self._pending.append(code)


class PickBridge(QObject):
    picked = Signal(float, float)

    @Slot(float, float)
    def notify(self, lat: float, lon: float) -> None:
        self.picked.emit(lat, lon)


# --- dialogs

class AboutDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"About {APP_NAME}")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        title = QLabel(f"<h2>{APP_NAME} {APP_VERSION}</h2>")
        layout.addWidget(title)
        body = QLabel(
            "Geolocation OSINT tool: gather public, geo-tagged information about a target "
            "and plot it on a map.<br><br>"
            f"<a href='{PROJECT_URL}'>Project</a><br>"
            f"<a href='{ISSUES_URL}'>Report a problem</a><br><br>"
            "Original concept by Ioannis Kakavas. Modernised single-file build: Python 3 / Qt 6."
        )
        body.setWordWrap(True)
        body.setOpenExternalLinks(True)
        layout.addWidget(body)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)


class UpdateCheckDialog(QDialog):
    def __init__(self, latest: str | None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Check for updates")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        if latest is None:
            layout.addWidget(
                QLabel("Could not reach the update service. Try again later.")
            )
        elif version_tuple(latest) > version_tuple(APP_VERSION):
            layout.addWidget(
                QLabel(
                    f"<b>Outdated.</b> Installed {APP_VERSION}, available {latest}."
                )
            )
            link = QLabel(f"<a href='{PROJECT_URL}'>Download the latest release</a>")
            link.setOpenExternalLinks(True)
            layout.addWidget(link)
        else:
            layout.addWidget(QLabel(f"You are up to date ({APP_VERSION})."))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class DateFilterDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Filter locations by date")
        today = QDate.currentDate()
        layout = QFormLayout(self)
        self.start_date = QDateEdit(today.addMonths(-1))
        self.start_date.setCalendarPopup(True)
        self.start_time = QTimeEdit(QTime(0, 0))
        self.end_date = QDateEdit(today)
        self.end_date.setCalendarPopup(True)
        self.end_time = QTimeEdit(QTime(23, 59))
        layout.addRow("Start", self.start_date)
        layout.addRow("", self.start_time)
        layout.addRow("End", self.end_date)
        layout.addRow("", self.end_time)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def _validate(self) -> None:
        if self.start() > self.end():
            QMessageBox.warning(
                self, "Invalid dates", "The start date must be before the end date."
            )
            return
        self.accept()

    def start(self) -> dt.datetime:
        return dt.datetime.combine(
            self.start_date.date().toPython(), self.start_time.time().toPython()
        )

    def end(self) -> dt.datetime:
        return dt.datetime.combine(
            self.end_date.date().toPython(), self.end_time.time().toPython()
        )


class PointFilterDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Filter locations by position")
        self.resize(820, 600)
        self.lat: float | None = None
        self.lon: float | None = None
        layout = QVBoxLayout(self)
        self.map = MapView(self)
        self.bridge = PickBridge(self)
        channel = QWebChannel(self.map.page())
        channel.registerObject("bridge", self.bridge)
        self.map.page().setWebChannel(channel)
        self.map.page().loadFinished.connect(
            lambda ok: self.map.js("enablePick()")
        )
        layout.addWidget(self.map, 1)
        row = QHBoxLayout()
        self.point_label = QLabel("Click the map to set the centre point")
        self.radius = QSpinBox()
        self.radius.setRange(1, 500000)
        self.radius.setValue(1000)
        self.unit = QComboBox()
        self.unit.addItems(["m", "km"])
        row.addWidget(self.point_label, 1)
        row.addWidget(QLabel("Radius"))
        row.addWidget(self.radius)
        row.addWidget(self.unit)
        layout.addLayout(row)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @Slot(float, float)
    def _picked(self, lat: float, lon: float) -> None:
        self.lat, self.lon = lat, lon
        self.point_label.setText(f"Centre: {lat:.6f}, {lon:.6f}")
        self.map.js(f"showPick({lat:.7f}, {lon:.7f})")

    def _accept(self) -> None:
        if self.lat is None or self.lon is None:
            QMessageBox.warning(self, "No point", "Pick a point on the map first.")
            return
        self.accept()

    def radius_m(self) -> float:
        value = float(self.radius.value())
        return value * 1000.0 if self.unit.currentText() == "km" else value


class SearchThread(QThread):
    results = Signal(list)
    failed = Signal(str)

    def __init__(
        self,
        query: str,
        plugin_names: list[str],
        max_results: int,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.query = query
        self.plugin_names = plugin_names
        self.max_results = max_results

    def run(self) -> None:
        collected: list[dict] = []
        errors: list[str] = []
        for name in self.plugin_names:
            plugin = PLUGIN_MANAGER.get(name)
            if not plugin:
                continue
            try:
                collected.extend(
                    plugin.searchForTargets(
                        self.query, {"max_results": self.max_results}
                    )
                    or []
                )
            except Exception as exc:
                logger.exception("Search failed for %s", name)
                errors.append(f"{plugin.label}: {exc}")
        if errors and not collected:
            self.failed.emit("\n".join(errors))
        else:
            self.results.emit(collected)


class ProjectWizard(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("New person project")
        self.resize(780, 640)
        self.selected_targets: list[dict] = []
        self._search_thread: SearchThread | None = None
        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.name_edit = QLineEdit()
        self.keywords_edit = QLineEdit()
        self.keywords_edit.setPlaceholderText(
            "comma separated keywords, e.g. John Doe, Berlin"
        )
        self.description_edit = QPlainTextEdit()
        self.description_edit.setMaximumHeight(80)
        form.addRow("Project name", self.name_edit)
        form.addRow("Keywords", self.keywords_edit)
        form.addRow("Description", self.description_edit)
        layout.addLayout(form)

        plugins_box = QGroupBox("Plugins")
        plugins_layout = QVBoxLayout(plugins_box)
        self.plugin_checks: dict[str, QCheckBox] = {}
        for plugin in PLUGIN_MANAGER.all():
            check = QCheckBox(f"{plugin.label} - {plugin.description}")
            check.setChecked(plugin.isConfigured())
            self.plugin_checks[plugin.name] = check
            plugins_layout.addWidget(check)
        layout.addWidget(plugins_box)

        search_row = QHBoxLayout()
        self.max_results = QSpinBox()
        self.max_results.setRange(1, 200)
        self.max_results.setValue(10)
        self.search_button = QPushButton("Search for targets")
        self.search_button.clicked.connect(self.run_search)
        search_row.addWidget(QLabel("Max results per plugin"))
        search_row.addWidget(self.max_results)
        search_row.addStretch(1)
        search_row.addWidget(self.search_button)
        layout.addLayout(search_row)

        self.results = QTableWidget(0, 4)
        self.results.setHorizontalHeaderLabels(
            ["Use", "Target", "Plugin", "Coordinates"]
        )
        self.results.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.results.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.results, 1)

        self.status = QLabel("")
        layout.addWidget(self.status)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def checked_plugins(self) -> list[str]:
        return [
            name
            for name, check in self.plugin_checks.items()
            if check.isChecked()
        ]

    def run_search(self) -> None:
        query = self.keywords_edit.text().strip() or self.name_edit.text().strip()
        plugins = self.checked_plugins()
        if not query:
            QMessageBox.warning(
                self, "Missing input", "Enter a name or keywords first."
            )
            return
        if not plugins:
            QMessageBox.warning(self, "No plugin", "Select at least one plugin.")
            return
        self.results.setRowCount(0)
        self.search_button.setEnabled(False)
        self.status.setText("Searching...")
        self._search_thread = SearchThread(
            query, plugins, self.max_results.value(), self
        )
        self._search_thread.results.connect(self.show_results)
        self._search_thread.failed.connect(self.search_failed)
        self._search_thread.finished.connect(
            lambda: self.search_button.setEnabled(True)
        )
        self._search_thread.start()

    @Slot(list)
    def show_results(self, targets: list[dict]) -> None:
        self.status.setText(
            f"{len(targets)} target(s) found. Untick anything you do not want."
        )
        for target in targets:
            row = self.results.rowCount()
            self.results.insertRow(row)
            check = QTableWidgetItem()
            check.setFlags(
                Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
            )
            check.setCheckState(Qt.CheckState.Checked)
            check.setData(Qt.ItemDataRole.UserRole, target)
            self.results.setItem(row, 0, check)
            self.results.setItem(
                row, 1, QTableWidgetItem(target.get("targetName", ""))
            )
            plugin = PLUGIN_MANAGER.get(target["pluginName"])
            self.results.setItem(
                row,
                2,
                QTableWidgetItem(
                    plugin.label if plugin else target["pluginName"]
                ),
            )
            self.results.setItem(
                row,
                3,
                QTableWidgetItem(
                    f"{target.get('latitude', 0):.5f}, "
                    f"{target.get('longitude', 0):.5f}"
                ),
            )

    @Slot(str)
    def search_failed(self, message: str) -> None:
        self.status.setText("Search failed.")
        QMessageBox.warning(self, "Search failed", message)

    def _accept(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, "Missing name", "Give the project a name.")
            return
        targets = []
        for row in range(self.results.rowCount()):
            item = self.results.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                targets.append(item.data(Qt.ItemDataRole.UserRole))
        if not targets:
            QMessageBox.warning(
                self, "No targets", "Run a search and keep at least one target."
            )
            return
        self.selected_targets = targets
        self.accept()

    def build_project(self) -> Project:
        return Project(
            projectName=self.name_edit.text().strip(),
            projectKeywords=[
                k.strip()
                for k in self.keywords_edit.text().split(",")
                if k.strip()
            ],
            projectDescription=self.description_edit.toPlainText().strip(),
            enabledPlugins=[
                {
                    "pluginName": name,
                    "searchOptions": {"max_results": self.max_results.value()},
                }
                for name in self.checked_plugins()
            ],
            selectedTargets=self.selected_targets,
        )


class PluginsConfigDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Plugin configuration")
        self.resize(900, 600)
        self._widgets: dict[str, dict[str, QWidget]] = {}
        layout = QHBoxLayout(self)

        self.list = QListWidget()
        self.list.setMaximumWidth(260)
        layout.addWidget(self.list)

        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)

        for plugin in PLUGIN_MANAGER.all():
            self.list.addItem(QListWidgetItem(plugin.label))
            self.stack.addWidget(self._build_page(plugin))
        self.list.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.list.setCurrentRow(0)

        side = QVBoxLayout()
        save = QPushButton("Apply all")
        save.clicked.connect(self.save_all)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        side.addWidget(save)
        side.addStretch(1)
        side.addWidget(close)
        layout.addLayout(side)

    def _build_page(self, plugin: InputPlugin) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        title = QLabel(f"<b>{plugin.label}</b><br>{plugin.description}")
        title.setWordWrap(True)
        outer.addWidget(title)
        form_host = QWidget()
        form = QGridLayout(form_host)
        widgets: dict[str, QWidget] = {}
        row = 0
        _, strings = plugin.readConfiguration("string_options")
        for key, value in (strings or {}).items():
            form.addWidget(QLabel(plugin.getLabelForKey(key)), row, 0)
            edit = QLineEdit(value)
            if key.startswith("hidden_"):
                edit.setEchoMode(QLineEdit.EchoMode.Password)
            widgets[f"string_options.{key}"] = edit
            form.addWidget(edit, row, 1)
            row += 1
        _, booleans = plugin.readConfiguration("boolean_options")
        for key, value in (booleans or {}).items():
            check = QCheckBox(plugin.getLabelForKey(key))
            check.setChecked(value.lower() == "true")
            widgets[f"boolean_options.{key}"] = check
            form.addWidget(check, row, 0, 1, 2)
            row += 1
        outer.addWidget(form_host)
        test = QPushButton("Test configuration")
        test.clicked.connect(lambda: self._test(plugin))
        outer.addWidget(test, 0, Qt.AlignmentFlag.AlignLeft)
        outer.addStretch(1)
        self._widgets[plugin.name] = widgets
        return page

    def _test(self, plugin: InputPlugin) -> None:
        ok, message = plugin.checkConfiguration()
        (QMessageBox.information if ok else QMessageBox.warning)(
            self, "Configuration test", message
        )

    def save_all(self) -> None:
        for name, widgets in self._widgets.items():
            for key, widget in widgets.items():
                section, option = key.split(".", 1)
                if isinstance(widget, QCheckBox):
                    CONFIG.set_value(
                        name, section, option, str(widget.isChecked()).lower()
                    )
                elif isinstance(widget, QLineEdit):
                    CONFIG.set_value(name, section, option, widget.text())
        CONFIG.save()


class AnalyzeThread(QThread):
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, project: Project, parent=None) -> None:
        super().__init__(parent)
        self.project = project

    def run(self) -> None:
        try:
            known = {l.id for l in self.project.locations}
            added: list[Location] = []
            errors: list[str] = []
            for target in self.project.selectedTargets:
                plugin = PLUGIN_MANAGER.get(target.get("pluginName", ""))
                if not plugin:
                    continue
                options = {}
                for entry in self.project.enabledPlugins:
                    if entry.get("pluginName") == plugin.name:
                        options = entry.get("searchOptions", {})
                try:
                    raw = plugin.returnLocations(target, options) or []
                except Exception as exc:
                    logger.exception("Plugin %s failed on %s", plugin.name, target)
                    errors.append(f"{plugin.label}: {exc}")
                    continue
                for item in raw:
                    location = Location(
                        plugin=item.get("plugin", plugin.label),
                        datetime=item.get("date") or dt.datetime.now(),
                        latitude=float(item["lat"]),
                        longitude=float(item["lon"]),
                        context=item.get("context", ""),
                        infowindow=item.get("infowindow", ""),
                        shortName=item.get(
                            "shortName", target.get("targetName", "")
                        ),
                    )
                    if location.id in known:
                        continue
                    known.add(location.id)
                    added.append(location)
            self.project.locations.extend(added)
            self.project.locations.sort(
                key=lambda l: l.datetime, reverse=True
            )
            if errors:
                logger.warning(
                    "Analysis finished with errors: %s", "; ".join(errors)
                )
            self.done.emit(self.project)
        except Exception as exc:
            logger.exception("Analysis crashed")
            self.failed.emit(str(exc))


# --- main window

class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {APP_VERSION}")
        self.resize(1280, 820)
        self.settings = QSettings("Creepy", "Creepy")
        self.projects: list[Project] = []
        self.current_project: Project | None = None
        self.visible_locations: list[Location] = []
        self.analysis_thread: AnalyzeThread | None = None

        self._build_actions()
        self._build_central()
        self._build_docks()
        self._build_menus()
        self._build_toolbar()

        self.setStatusBar(QStatusBar(self))

        geometry = self.settings.value("geometry")
        if geometry:
            self.restoreGeometry(geometry)

        self.refresh_projects()

    # UI construction ---
    def _act(
        self,
        text: str,
        slot,
        shortcut: str | None = None,
        checkable: bool = False,
    ) -> QAction:
        action = QAction(text, self)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        action.setCheckable(checkable)
        if checkable:
            action.toggled.connect(slot)
        else:
            action.triggered.connect(lambda _checked=False: slot())
        return action

    def _build_actions(self) -> None:
        self.act_new = self._act(
            "&New person project...", self.show_project_wizard, "Ctrl+N"
        )
        self.act_analyze = self._act(
            "&Analyze project", self.analyze_project, "Ctrl+R"
        )
        self.act_reanalyze = self._act(
            "Re-&analyze project", self.analyze_project, "Ctrl+Shift+R"
        )
        self.act_draw = self._act(
            "&Draw locations", self.present_locations, "Ctrl+D"
        )
        self.act_delete = self._act(
            "Delete project", self.delete_project, "Ctrl+Del"
        )
        self.act_export_csv = self._act(
            "Export CSV...", lambda: self.export_csv(filtering=False)
        )
        self.act_export_kml = self._act(
            "Export KML...", lambda: self.export_kml(filtering=False)
        )
        self.act_export_csv_filtered = self._act(
            "Export filtered CSV...", lambda: self.export_csv(filtering=True)
        )
        self.act_export_kml_filtered = self._act(
            "Export filtered KML...", lambda: self.export_kml(filtering=True)
        )
        self.act_filter_date = self._act(
            "Filter by &date...", self.filter_by_date, "Ctrl+Shift+D"
        )
        self.act_filter_point = self._act(
            "Filter by &position...", self.filter_by_point, "Ctrl+Shift+P"
        )
        self.act_clear_filters = self._act(
            "&Remove all filters", self.clear_filters
        )
        self.act_heatmap = self._act(
            "Show &heatmap", self.toggle_heatmap, checkable=True
        )
        self.act_plugins = self._act(
            "&Plugin configuration...", self.show_plugin_config, "Ctrl+P"
        )
        self.act_updates = self._act(
            "Check for &updates...", self.check_updates
        )
        self.act_report = self._act(
            "&Report a problem...",
            lambda: QDesktopServices.openUrl(QUrl(ISSUES_URL)),
        )
        self.act_about = self._act(
            f"&About {APP_NAME}...", lambda: AboutDialog(self).exec()
        )
        self.act_quit = self._act("E&xit", self.close, "Ctrl+Q")

    def _build_central(self) -> None:
        write_map_html()
        self.stack = QStackedWidget(self)
        self.map = MapView(self)
        self.stack.addWidget(self.map)
        self.summary = QTextBrowser(self)
        self.stack.addWidget(self.summary)
        self.setCentralWidget(self.stack)

    def _build_docks(self) -> None:
        self.dock_projects = QDockWidget("Projects", self)
        self.tree_projects = QTreeWidget()
        self.tree_projects.setHeaderLabels(["Project", "Created"])
        self.tree_projects.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.tree_projects.customContextMenuRequested.connect(
            self.project_context_menu
        )
        self.tree_projects.itemClicked.connect(self.project_selected)
        self.tree_projects.itemDoubleClicked.connect(self.project_activated)
        self.dock_projects.setWidget(self.tree_projects)
        self.addDockWidget(
            Qt.DockWidgetArea.LeftDockWidgetArea, self.dock_projects
        )

        self.dock_locations = QDockWidget("Locations", self)
        self.table_locations = QTableWidget(0, 4)
        self.table_locations.setHorizontalHeaderLabels(
            ["Date", "Name", "Latitude", "Longitude"]
        )
        self.table_locations.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.table_locations.horizontalHeader().setStretchLastSection(True)
        self.table_locations.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.table_locations.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.table_locations.itemSelectionChanged.connect(
            self.show_location_details
        )
        self.table_locations.cellDoubleClicked.connect(self.center_on_row)
        self.dock_locations.setWidget(self.table_locations)
        self.addDockWidget(
            Qt.DockWidgetArea.BottomDockWidgetArea, self.dock_locations
        )

        self.dock_details = QDockWidget("Current location", self)
        details = QWidget()
        form = QFormLayout(details)
        self.detail_name = QLabel("-")
        self.detail_date = QLabel("-")
        self.detail_source = QLabel("-")
        self.detail_context = QLabel("-")
        self.detail_context.setWordWrap(True)
        self.detail_context.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        form.addRow("Name", self.detail_name)
        form.addRow("Date", self.detail_date)
        form.addRow("Source", self.detail_source)
        form.addRow("Context", self.detail_context)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(details)
        self.dock_details.setWidget(scroll)
        self.addDockWidget(
            Qt.DockWidgetArea.RightDockWidgetArea, self.dock_details
        )

    def _build_menus(self) -> None:
        bar = self.menuBar()
        file_menu = bar.addMenu("&File")
        for action in (
            self.act_new,
            self.act_analyze,
            self.act_reanalyze,
            self.act_draw,
            self.act_delete,
            None,
            self.act_export_csv,
            self.act_export_kml,
            self.act_export_csv_filtered,
            self.act_export_kml_filtered,
            None,
            self.act_quit,
        ):
            file_menu.addSeparator() if action is None else file_menu.addAction(
                action
            )

        view_menu = bar.addMenu("&View")
        view_menu.addAction(self.dock_projects.toggleViewAction())
        view_menu.addAction(self.dock_locations.toggleViewAction())
        view_menu.addAction(self.dock_details.toggleViewAction())
        view_menu.addSeparator()
        view_menu.addAction(self.act_heatmap)

        filter_menu = bar.addMenu("Fi&lters")
        for action in (
            self.act_filter_date,
            self.act_filter_point,
            self.act_clear_filters,
        ):
            filter_menu.addAction(action)

        tools_menu = bar.addMenu("&Tools")
        tools_menu.addAction(self.act_plugins)
        tools_menu.addAction(self.act_updates)

        help_menu = bar.addMenu("&Help")
        help_menu.addAction(self.act_report)
        help_menu.addAction(self.act_about)

    def _build_toolbar(self) -> None:
        toolbar = QToolBar("Main", self)
        toolbar.setIconSize(QSize(20, 20))
        toolbar.setMovable(False)
        for action in (
            self.act_new,
            self.act_analyze,
            self.act_reanalyze,
            self.act_export_csv,
            self.act_heatmap,
        ):
            toolbar.addAction(action)
        self.addToolBar(toolbar)

    # project handling ---
    def refresh_projects(self) -> None:
        self.projects = load_all_projects()
        self.tree_projects.clear()
        for project in sorted(
            self.projects, key=lambda p: p.dateCreated, reverse=True
        ):
            item = QTreeWidgetItem(
                [
                    project.projectName,
                    project.dateCreated.strftime("%Y-%m-%d %H:%M"),
                ]
            )
            item.setData(0, Qt.ItemDataRole.UserRole, project)
            self.tree_projects.addTopLevelItem(item)
        if self.current_project:
            self.stack.setCurrentIndex(0)
            self.present_locations()

    def project_selected(self, item: QTreeWidgetItem) -> None:
        project = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(project, Project):
            self.current_project = project
            self.summary.setPlainText(self.project_summary(project))

    def project_activated(self, item: QTreeWidgetItem) -> None:
        project = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(project, Project):
            self.current_project = project
            self.stack.setCurrentIndex(0)
            self.present_locations()

    def project_context_menu(self, pos) -> None:
        item = self.tree_projects.itemAt(pos)
        if not item:
            return
        project = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(project, Project):
            return
        self.current_project = project
        menu = QMenu(self)
        if project.locations:
            for action in (
                self.act_reanalyze,
                self.act_draw,
                self.act_delete,
                self.act_export_csv,
                self.act_export_kml,
                self.act_export_csv_filtered,
                self.act_export_kml_filtered,
            ):
                menu.addAction(action)
        else:
            menu.addAction(self.act_analyze)
            menu.addAction(self.act_delete)
        menu.exec(self.tree_projects.viewport().mapToGlobal(pos))

    def project_summary(self, project: Project) -> str:
        return (
            f"Project: {project.projectName}\n"
            f"Created: {project.dateCreated:%Y-%m-%d %H:%M}\n"
            f"Keywords: {', '.join(project.projectKeywords) or '-'}\n"
            f"Targets: {len(project.selectedTargets)}\n"
            f"Locations: {len(project.locations)}\n"
            f"{project.projectDescription}"
        )

    def show_project_wizard(self) -> None:
        wizard = ProjectWizard(self)
        if not wizard.exec():
            return
        project = wizard.build_project()
        project.save()
        self.current_project = project
        self.refresh_projects()
        self.analyze_project()

    def delete_project(self) -> None:
        project = self.current_project
        if not project:
            self.warn("No project selected", "Select a project first.")
            return
        if project.isAnalysisRunning:
            self.warn("Analysis running", "Wait for the analysis to finish.")
            return
        answer = QMessageBox.question(
            self,
            "Delete project",
            f"Delete '{project.projectName}' and all of its locations?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        project.delete()
        if self.current_project is project:
            self.current_project = None
        self.refresh_projects()

    # analysis ---
    def analyze_project(self) -> None:
        project = self.current_project
        if not project:
            self.warn("No project selected", "Select a project first.")
            return
        if project.isAnalysisRunning:
            self.warn("Analysis running", "Wait for the analysis to finish.")
            return
        project.isAnalysisRunning = True
        self.statusBar().showMessage("Analyzing project...")
        self.analysis_thread = AnalyzeThread(project, self)
        self.analysis_thread.done.connect(self.analysis_finished)
        self.analysis_thread.failed.connect(self.analysis_failed)
        self.analysis_thread.start()

    @Slot(object)
    def analysis_finished(self, project: Project) -> None:
        project.isAnalysisRunning = False
        project.save()
        self.statusBar().showMessage("Analysis complete.")
        if not project.locations:
            self.warn(
                "No locations",
                "The plugins returned no locations for this project.",
            )
        self.refresh_projects()
        self.present_locations()

    @Slot(str)
    def analysis_failed(self, message: str) -> None:
        if self.current_project:
            self.current_project.isAnalysisRunning = False
        self.statusBar().showMessage("Analysis failed.")
        self.warn("Analysis failed", message)

    # map / table ---
    def present_locations(self) -> None:
        project = self.current_project
        self.map.js("clearMarkers()")
        self.visible_locations = []
        if not project:
            self.table_locations.setRowCount(0)
            return
        self.visible_locations = [l for l in project.locations if l.visible]
        for location in self.visible_locations:
            self.map.js(
                f"addMarker({location.latitude:.7f}, {location.longitude:.7f}, "
                f"{json.dumps(location.infowindow)})"
            )
        if self.visible_locations:
            first = self.visible_locations[0]
            self.map.js(
                f"centerMap({first.latitude:.7f}, {first.longitude:.7f})"
            )
            self.map.js("setZoom(15)")
            if self.act_heatmap.isChecked():
                self.refresh_heatmap()
        self.fill_table()

    def fill_table(self) -> None:
        self.table_locations.setRowCount(len(self.visible_locations))
        for row, location in enumerate(self.visible_locations):
            for column, text in enumerate(
                (
                    location.datetime.strftime("%Y-%m-%d %H:%M"),
                    location.shortName,
                    f"{location.latitude:.5f}",
                    f"{location.longitude:.5f}",
                )
            ):
                item = QTableWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, location)
                self.table_locations.setItem(row, column, item)

    def show_location_details(self) -> None:
        rows = self.table_locations.selectionModel().selectedRows()
        if not rows:
            return
        location = self.table_locations.item(
            rows[0].row(), 0
        ).data(Qt.ItemDataRole.UserRole)
        if not isinstance(location, Location):
            return
        self.detail_name.setText(location.shortName)
        self.detail_date.setText(location.datetime.strftime("%Y-%m-%d %H:%M:%S"))
        self.detail_source.setText(location.plugin)
        self.detail_context.setText(location.context)
        self.map.js(
            f"centerMap({location.latitude:.7f}, {location.longitude:.7f})"
        )

    def center_on_row(self, row: int, _column: int) -> None:
        item = self.table_locations.item(row, 0)
        if not item:
            return
        location = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(location, Location):
            self.map.js(
                f"centerMap({location.latitude:.7f}, {location.longitude:.7f})"
            )
            self.map.js("setZoom(18)")

    def toggle_heatmap(self, checked: bool) -> None:
        if checked:
            self.refresh_heatmap()
            self.map.js("hideMarkers()")
        else:
            self.map.js("hideHeatmap()")
            self.map.js("showMarkers()")

    def refresh_heatmap(self) -> None:
        points = [[l.latitude, l.longitude, 1.0] for l in self.visible_locations]
        self.map.js(f"showHeatmap({json.dumps(json.dumps(points))})")

    # filters ---
    def filter_by_date(self) -> None:
        if not self.require_project():
            return
        dialog = DateFilterDialog(self)
        if not dialog.exec():
            return
        start, end = dialog.start(), dialog.end()
        for location in self.current_project.locations:  # type: ignore[union-attr]
            location.visible = start <= location.datetime <= end
        self.present_locations()

    def filter_by_point(self) -> None:
        if not self.require_project():
            return
        dialog = PointFilterDialog(self)
        dialog.bridge.picked.connect(dialog._picked)
        if not dialog.exec():
            return
        radius = dialog.radius_m()
        for location in self.current_project.locations:  # type: ignore[union-attr]
            distance = haversine_m(
                dialog.lat, dialog.lon, location.latitude, location.longitude
            )
            location.visible = distance <= radius
        self.present_locations()

    def clear_filters(self) -> None:
        if not self.require_project():
            return
        for location in self.current_project.locations:  # type: ignore[union-attr]
            location.visible = True
        self.present_locations()

    def require_project(self) -> bool:
        if not self.current_project:
            self.warn("No project selected", "Select a project first.")
            return False
        return True

    # exports ---
    def export_csv(self, filtering: bool) -> None:
        project = self.current_project
        if not self.require_project():
            return
        if not project.locations:
            self.warn("No locations", "This project has no locations to export.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export CSV",
            str(Path.home() / f"{project.file_stem}.csv"),
            "CSV files (*.csv);;All files (*.*)",
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle, quoting=csv.QUOTE_ALL)
                writer.writerow(
                    ("Timestamp", "Latitude", "Longitude", "Name", "Source", "Context")
                )
                for location in project.locations:
                    if filtering and not location.visible:
                        continue
                    writer.writerow(
                        (
                            location.datetime.strftime("%Y-%m-%d %H:%M:%S %z"),
                            location.latitude,
                            location.longitude,
                            location.shortName,
                            location.plugin,
                            location.context,
                        )
                    )
            self.statusBar().showMessage(f"CSV exported to {path}")
        except OSError as exc:
            logger.exception("CSV export failed")
            self.warn("Export failed", str(exc))

    def export_kml(self, filtering: bool) -> None:
        project = self.current_project
        if not self.require_project():
            return
        if not project.locations:
            self.warn("No locations", "This project has no locations to export.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export KML",
            str(Path.home() / f"{project.file_stem}.kml"),
            "KML files (*.kml);;All files (*.*)",
        )
        if not path:
            return
        chunks = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
            f"<name>{html.escape(project.projectName)}.kml</name>",
        ]
        for location in project.locations:
            if filtering and not location.visible:
                continue
            timestamp = html.escape(
                location.datetime.strftime("%Y-%m-%d %H:%M:%S")
            )
            coordinates = f"{location.longitude},{location.latitude},0"
            chunks.extend(
                [
                    "<Placemark>",
                    f"<name>{timestamp}</name>",
                    f"<description>{html.escape(location.context)}</description>",
                    f"<Point><coordinates>{coordinates}</coordinates></Point>",
                    "</Placemark>",
                ]
            )
        chunks.append("</Document></kml>")
        try:
            Path(path).write_text("\n".join(chunks), encoding="utf-8")
            self.statusBar().showMessage(f"KML exported to {path}")
        except OSError as exc:
            logger.exception("KML export failed")
            self.warn("Export failed", str(exc))

    # misc ---
    def show_plugin_config(self) -> None:
        PluginsConfigDialog(self).exec()

    def check_updates(self) -> None:
        latest = None
        try:
            latest = http_get(VERSION_URL, expect_json=False, timeout=8).strip()
        except Exception:
            logger.exception("Update check failed")
        UpdateCheckDialog(latest, self).exec()

    def warn(self, title: str, text: str) -> None:
        QMessageBox.warning(self, title, text)

    def closeEvent(self, event) -> None:
        self.settings.setValue("geometry", self.saveGeometry())
        if self.analysis_thread and self.analysis_thread.isRunning():
            self.analysis_thread.wait(4000)
        super().closeEvent(event)


# --- main

def main() -> int:
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "ai.venice.creepy.2"
            )
        except (AttributeError, OSError) as exc:
            logger.debug("Could not set Windows AppUserModelID: %s", exc)

    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setFont(QFont("Segoe UI", 9))

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
