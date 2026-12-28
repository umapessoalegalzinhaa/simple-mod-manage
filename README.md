# 🦍 Simple Mod Manager — Gorilla Tag (PCVR)

A fast, lightweight, and **100% open-source** Mod Manager for **Gorilla Tag** on Steam PCVR, built natively in **C# (.NET Windows Forms)**.

[![Latest Release](https://shields.io)](https://github.com)
[![Language](https://shields.io)](https://github.com)
[![Triage Score](https://shields.io)](https://tria.ge)

---

## ✨ Features

* **🔍 Auto-Detection:** Automatically locates your Gorilla Tag Steam directory via Windows Registry and Steam library manifests (`libraryfolders.vdf`).
* **📦 1-Click Official Installers:** Downloads and installs the latest official releases of **BepInEx x64** and **Utilla** directly from GitHub.
* **🧩 Easy Plugin Management:** Drag and drop `.dll` mods into the manager, toggle them on/off (`.disabled`), or remove them cleanly.
* **🛡️ Automatic Backups:** Creates timestamped backups in `%AppData%\ModManager\Backups` before modifying your game files.
* **🚀 Self-Contained Executable:** No extra runtimes required—just download and run `ModManager.exe`.

---

## 📥 How to Download & Use

1. Go to the **[Releases](https://github.com)** page and download the latest **`ModManager.exe`**.
2. Run **`ModManager.exe`** (if Windows SmartScreen shows a prompt because the binary is unsigned, click **More info** → **Run anyway**).
3. Verify your game path on the **Home** tab (or select it manually in **Settings**).
4. Open the **Installer** tab to install **BepInEx x64** and **Utilla**.
5. Drag and drop your `.dll` mods into the **Mods** tab and click **Play**!

---

## 🌐 Companion Web App: Gorilla Tag Hub

Looking for active lobbies or want to share your private room code? Check out our companion web app (works on **Meta Quest Browser, iOS, Android, and PC**):

👉 **[Open Gorilla Tag Hub (Live Rooms)](https://github.io)**

---

## 🔒 Safety & Transparency

* **Open Source:** The entire C# source code (`Program.cs` & `SimpleModManager.csproj`) is publicly available in this repository.
* **Automated Cloud Builds:** Every release is compiled directly on Microsoft Windows runners via **GitHub Actions**.
* **Sandbox Verified:** Verified clean with a **1/10 score** and **0 behavioral signatures** on [Hatching Triage](https://tria.ge).

---

## ⚠️ Disclaimer

This project is an independent community tool and is not affiliated with Another Axiom or Gorilla Tag. Please follow the official Gorilla Tag Modding Policy and use mods only in modded lobbies.
