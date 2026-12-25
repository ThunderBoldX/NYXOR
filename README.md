<div align="center">

<img src="docs/assets/nyxor-banner.svg" alt="NYXOR — grinds while you sleep. Moon, Twitch Drops and Channel Points." width="100%">

**Twitch Drops and Channel Points on Android and Windows.**<br>
Choose your games and channels, track rewards, and let NYXOR work in the background.

![Android 8.0+](https://img.shields.io/badge/Android-8.0%2B-b6ebd5?style=flat-square&logo=android&logoColor=b6ebd5&labelColor=201c29)
![Windows 10/11 x64](https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-b6ebd5?style=flat-square&labelColor=201c29)
![Release 2.4.8](https://img.shields.io/badge/release-2.4.8-c3a6f5?style=flat-square&labelColor=201c29)
![Ukrainian and English](https://img.shields.io/badge/languages-UK%20%2F%20EN-c3a6f5?style=flat-square&labelColor=201c29)
[![MIT License](https://img.shields.io/badge/license-MIT-b6ebd5?style=flat-square&labelColor=201c29)](LICENSE)

**English** · [🇺🇦 Українська](README_UK.md)<br>
[Releases & APK](https://github.com/ThunderBoldX/NYXOR/releases) · [Install](#installation) · [Screenshots](#take-a-look) · [Android guide](android/README.md)


**[Download Android 2.4.8](https://github.com/ThunderBoldX/NYXOR/releases/tag/v2.4.8)** · **[Download Windows 2.4.8](https://github.com/ThunderBoldX/NYXOR/releases/tag/v2.4.8)**

</div>

## Take a look

### Windows preview

The same style and farming engine in a desktop window, with sidebar navigation, system tray controls and optional startup after Windows login. Requires **Windows 10/11 x64** and **Google Chrome for Twitch login**. [Download the Windows 2.4.8 installer](https://github.com/ThunderBoldX/NYXOR/releases/tag/v2.4.8).

The window opens maximized within the current display's work area. Startup can open only NYXOR or also start farming. Game search uses Twitch's public catalog, with matching artwork and live channels for points.

![Windows overview with fictional demo data](docs/screenshots/windows/en/overview.png)

Multiple Twitch accounts can farm concurrently, with separate logins, lists, progress and history. The Accounts page and account selector identify which profile you are viewing. Setup requests administrator permission automatically. Chrome closes after login; farming uses the saved session. A minimal-resource mode reduces background checks, and minimize hides the window in the tray for single-click restoration.

![Windows Accounts page with fictional demo data](docs/screenshots/windows/en/accounts.png)

[Windows installation and build guide](desktop/README.md) · [Desktop settings screenshot](docs/screenshots/windows/en/settings.png)

### Android

A dark palette, moon accents, rounded cards and smooth transitions. One place for your drops, channels and points.

<table>
  <tr>
    <td align="center" width="50%"><strong>Your night shift</strong><br><sub>Active stream, balance and Drops progress</sub></td>
    <td align="center" width="50%"><strong>Your game, your channels</strong><br><sub>Browse live channels and sort by viewer count</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/en/overview.png" alt="NYXOR overview: Rust, two Drops campaigns and Channel Points balance" width="320"></td>
    <td align="center"><img src="docs/screenshots/en/points.png" alt="Games for points: Rust channels ordered by fewest viewers first" width="320"></td>
  </tr>
  <tr>
    <td align="center"><strong>Your history, under control</strong><br><sub>Select channels and remove history entries</sub></td>
    <td align="center"><strong>Something to save for</strong><br><sub>Channel rewards, prices and points still needed</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/en/history.png" alt="Watched history with two selected channels and credited point totals" width="320"></td>
    <td align="center"><img src="docs/screenshots/en/rewards.png" alt="Channel reward catalog with prices and availability" width="320"></td>
  </tr>
  <tr>
    <td align="center"><strong>Rewards, by game</strong><br><sub>Filter your latest claimed Drops</sub></td>
    <td align="center"><strong>Choose your power mode</strong><br><sub>Optional energy saving in Settings</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/en/activity.png" alt="Filter your latest claimed Drops" width="320"></td>
    <td align="center"><img src="docs/screenshots/en/settings.png" alt="Optional energy saving in Settings" width="320"></td>
  </tr>
  <tr>
    <td align="center"><strong>Separate accounts</strong></td>
    <td align="center"><strong>Select and remove profiles</strong></td>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/en/accounts.png" alt="Separate accounts" width="320"></td>
    <td align="center"><img src="docs/screenshots/en/accounts-selection.png" alt="Select and remove profiles" width="320"></td>
  </tr>
</table>

<sub>Actual English interface captured in demo mode. Channels, rewards, balances and progress are fictional examples. Android system bars are not shown. Ukrainian screenshots are available in the Ukrainian README.</sub>

## What NYXOR does

| | Feature |
| :--- | :--- |
| 🌙 **Android app** | Install one APK with the interface and farming engine built in. |
| 🎁 **Twitch Drops** | Campaign discovery, reward progress and automatic claiming of eligible drops. Finds a shared streamer for multiple campaigns when their requirements allow it. |
| 🎮 **Games and streamers** | Separate priority lists for Drops, named channels and points farming by game. List changes apply without restarting. |
| ✨ **Channel Points** | Balance tracking, automatic bonus claims, channel selection by viewer count and watched-channel history. |
| 🛍️ **Channel rewards** | A catalog below Drops progress shows prices, availability and what you can afford. Redeem on Twitch. |
| 🔁 **Controlled raids** | Raid destinations must match your streamers or games for points. Raids can be disabled. |
| 🔋 **Background operation** | A status notification with a stop action and optional startup after reboot. |
| 🌍 **Two languages** | Ukrainian and English, switchable in Settings. |

## New in 2.4.8

- On Windows, choose **Settings → Performance → Switch to background mode**. Farming runs without a window or tray icon and resumes at Windows sign-in if startup is enabled. Background mode skips local activity, statistics, reward history and channel history.
- In Task Manager, right-click a column header under **Processes** and enable **Command line**. Each worker shows the saved login at launch as `--account=@login`. Account cards in the app show the current PID.
- **Android sign-in**. Twitch currently rejects new device code requests with `400 invalid client`. Keep your existing session and app data. [Track the issue](https://github.com/ThunderBoldX/NYXOR/issues/1).

## New in 2.4.4 — Android and Windows

- Automatic saved Twitch access renewal on Windows without opening Chrome.
- Stable channel selection with verified coverage of multiple campaigns.
- Full live segment checks every 20 seconds, including in saving modes.
- Improved Android screen-off farming and a warning when Twitch stops confirming minutes.

Both installers are in the same [release Assets](https://github.com/ThunderBoldX/NYXOR/releases/tag/v2.4.8).

## New in Android 2.4.0

- Separate accounts with independent logins, lists, farming, history and Journal. Switch views without stopping other farms.
- Hold an account card to select and delete several profiles, or cancel selection.
- Twitch reward images in active Drops and a claimed-reward inventory with a game filter.
- Rounded animated mobile dropdowns and reduced screen polling in energy saver.

[Download the Android 2.4.8 APK](https://github.com/ThunderBoldX/NYXOR/releases/tag/v2.4.8). Install it over the previous version without uninstalling; the signing certificate is unchanged.

[Account selection screenshot](docs/screenshots/en/accounts-selection.png) · [Android account guide](android/README.md)

## New in 2.3.1

- A smooth crescent logo and a properly centered settings shortcut.
- Twitch game artwork replaces initials on the current-stream card.
- Hold a watched-channel row to select and delete history entries. Streamer priorities stay unchanged.
- Activity records each confirmed claim, keeps the latest 500 rewards and filters them by game.
- Optional **Energy saver** reduces network checks, screen updates and animations. Android keeps the CPU awake while farming in this mode; playback remains on a 20-second cadence. Actual battery savings vary by phone and network.

## Installation

Requires **Android 8.0+**, a 64-bit ARM device and an internet connection. The build also includes x86_64 for emulators.

1. Open [Releases](https://github.com/ThunderBoldX/NYXOR/releases), select a version and download its **`.apk`** under **Assets**. If an APK has not been published yet, [build it from source](android/README.md#збірка-з-вихідного-коду).
2. Open the APK on your phone. Allow installation from that source if Android asks.
3. Open NYXOR → **Settings → Connect Twitch**. Copy the code, open Twitch and confirm it. Enter your password only on Twitch’s website.
4. Add Drops categories in **Games**, specific channels in **Streamers**, or categories in **Points → Games for points**.
5. Tap **Start** on **Overview**. Allow notifications to see the status in your notification shade and on your lock screen.

Having trouble confirming the code on your phone? Open [twitch.tv/activate](https://www.twitch.tv/activate) on a computer, enter the code shown in NYXOR, then return to the app.

**Updates:** install the new APK over the existing app. Builds signed with the same key can preserve your account and settings; you do not need to uninstall first.

## How a stream is selected

```text
Available Drops for games in your list
                  ↓ otherwise
Your live streamers with Channel Points available
                  ↓ otherwise
Live channels in your “Games for points” categories
```

NYXOR uses one stream at a time per account. Android and Windows can run several separate accounts concurrently. Drops campaigns determine eligible channels, so a Drops streamer may be outside your **Streamers** list. Points farming stays within your allowed channels or games and checks that points are available.

**Most viewers first / Fewest viewers first** controls the search for the next channel. When Twitch returns only part of the directory, the app labels the list as incomplete.

## Background operation

Enable startup after reboot in **Settings → Background operation**. It is off by default and requires a saved login, configured lists and the phone’s first unlock after reboot.

Allow unrestricted battery use for NYXOR if your phone offers that option. Closing the app window does not stop the service, but **Force stop** or a manufacturer’s memory cleaner may require opening it manually. See the [Android guide](android/README.md) for details.

## A few things to know

- **Points history starts with version 2.2.** It records observed balance increases while watching. Spending between checks can affect the count.
- **Rewards are not purchased automatically.** The catalog shows the current channel’s offerings; redemption happens on Twitch.
- **Your data stays on your device.** The APK stores login data, lists and history in its private app directory. Keep tokens, cookies, logs and signing keys out of the repository.
- NYXOR is an independent, unofficial project and is not affiliated with Twitch. Drops and points availability depends on Twitch and the requirements of each campaign or channel.

## Development and support

| Link | Contents |
| :--- | :--- |
| [Android guide](android/README.md) | Installation, background service, diagnostics and APK build instructions, in Ukrainian |
| [Development](docs/DEVELOPMENT.md) | Repository structure, shared engine and local checks |
| [Changelog](docs/CHANGELOG.md) | Project changes |
| [Publishing on GitHub](docs/PUBLISHING.md) | Repository, screenshots and APK release checklist, in Ukrainian |
| [Report an issue](https://github.com/ThunderBoldX/NYXOR/issues) | Include NYXOR version, phone model, Android version and steps to reproduce |

Distributed under the [MIT License](LICENSE).

<div align="center">

🌙 **Nyxor — grinds while you sleep.**

</div>
