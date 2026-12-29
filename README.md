# Creepy 2.0

[![Python](https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/PySide6-41CD52?style=for-the-badge&logo=qt&logoColor=white)](https://doc.qt.io/qtforpython-6/)
[![License](https://img.shields.io/badge/License-MIT-green?style=for-the-badge)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows_11-blue?style=for-the-badge&logo=windows11&logoColor=white)]()

**Single-file geolocation OSINT client** — search public geo-tagged APIs, plot the results on a map, and export. Python 3.10+, PySide6 (Qt 6), Windows 11.

---

## ⚠️ Responsible Use — Read First

This tool aggregates **public, geo-tagged data about a subject** and plots it on a map. That is a surveillance capability, and the responsible-use bounds are not optional:

**Acceptable:**
- **Self-audit** — point it at your own accounts (Flickr, etc.) to see what your public posts reveal about your home, workplace, and routine, then clean up what shouldn't be public.
- **Authorized research** — OSINT exercises on public figures with explicit legal sign-off, or on a data subject who has given written permission.
- **Plugin development** — testing new plugins against synthetic data or your own accounts.
- **Journalism and academic research** with an ethics review, on public figures and public events.

**Not acceptable:**
- Searching for someone else's handle to build a movement history, locate their home/workplace, or establish a pattern of life.
- Any use covered by a protective order, harassment law, or the site's terms of service.
- Automated collection against services whose user agreements prohibit scraping (LinkedIn, most social platforms).

The `FlickrPlugin` in this build queries Flickr's public geo-search endpoint. That plugin is **the surveillance plugin** — the other three (Manual Coordinates, Nominatim, Wikipedia) are pure geocoding and have no tracking capability. Run Flickr against your own account or with documented consent, nothing else.

If the person whose data you'd analyze would object if they found out — don't.

---

## Overview

Creepy 2.0 is a rewrite of the original [Creepy](https://github.com/ilektrojohn/creepy) OSINT tool for Python 3 and Qt 6. Everything — UI, models, storage, plugin host, map — lives in one file (`creepy.py`). No external UI files, no map assets to ship, no dead dependencies.

| Legacy | 2.0 |
|---|---|
| PyQt4 / QtWebKit | PySide6 / QtWebEngine |
| `yapsy` plugin host | Custom `InputPlugin` + `PluginManager` |
| `ConfigObj` | `configparser` INI |
| `distutils.version` | `tuple[int, ...]` comparison |
| `urllib2` | `requests` (with `urllib` fallback) |
| `shelve` storage | JSON files |
| `.ui` files | Python-built UI |
| `QWebPage.addToJavaScriptWindowObject` | `QWebChannel` + `qwebchannel.js` |

---

## Features

- **Plugin system** — four built-ins (Manual Coordinates, Nominatim, Wikipedia, Flickr) plus drop-in plugins loaded from `plugins/*.py`
- **Background analysis** — `QThread` + Signal/Slot; the UI stays responsive while plugins hit network APIs
- **Leaflet map** — markers, marker clustering, popups, heat layer, all driven from Python via `runJavaScript`
- **Pick-a-point filter** — click the map to set a center; filter locations by haversine radius
- **Date filter** — filter locations to a date range
- **CSV + KML export** — filtered or full, UTF-8 with BOM so Excel doesn't mangle non-ASCII
- **JSON project storage** — `projects/<name>.json`, hash-based location dedup, no schema migration headaches
- **Plugin config dialog** — per-plugin string/boolean options persisted to INI
- **Update checker** — pulls a version file and compares
- **Windows 11 integration** — Segoe UI, high-DPI pass-through, taskbar AppUserModelID, `%LOCALAPPDATA%` fallback when the script folder is read-only

---

## Installation

**Requirements:** Python 3.10+, Windows 11 (macOS/Linux should work but aren't the target).

```bash
pip install PySide6 requests
