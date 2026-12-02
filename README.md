<div align="center">

<img src="app/static/icon.png" alt="Ultimator Meeting Companion icon" width="112">

# Ultimator Meeting Companion

**A real-time AI meeting assistant for Windows that listens without joining the call.**<br>
It transcribes on your PC, suggests answers as questions are asked, and learns from every meeting.

![Windows 10/11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6?logo=windows&logoColor=white)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Speech to text: local](https://img.shields.io/badge/Speech--to--text-runs%20locally-2EA44F)
![AI: Claude, ChatGPT, Gemini](https://img.shields.io/badge/AI-Claude%20%7C%20ChatGPT%20%7C%20Gemini-D7263D)

[![Download for Windows](https://img.shields.io/badge/%E2%AC%87%20Download%20for%20Windows-Setup.exe-D7263D?style=for-the-badge)](https://github.com/afzalwasfi/ultimator-meeting-companion/releases/latest/download/Ultimator-Meeting-Companion-Setup.exe)

[Features](#features) · [How it works](#how-it-works) · [Quick start](#quick-start) · [Using it](#using-it-in-a-meeting) · [Privacy](#privacy-and-your-data) · [Troubleshooting](#troubleshooting)

<img src="docs/screenshots/live.png" alt="The live tab during a meeting: suggested answers above, live transcript below" width="380">

</div>

---

## Table of contents

- [Features](#features)
- [How it works](#how-it-works)
  - [From question to answer](#from-question-to-answer)
- [Quick start](#quick-start)
  - [Requirements](#requirements)
  - [Install and run](#install-and-run)
  - [Add an AI account](#add-an-ai-account)
- [Using it in a meeting](#using-it-in-a-meeting)
  - [Interview and Casual modes](#interview-and-casual-modes)
  - [Keyboard shortcuts](#keyboard-shortcuts)
- [Memory: how it learns](#memory-how-it-learns)
  - [Editing past meetings](#editing-past-meetings)
- [Privacy and your data](#privacy-and-your-data)
- [Settings](#settings)
- [Resetting the program](#resetting-the-program)
- [Building the installer](#building-the-installer)
- [Troubleshooting](#troubleshooting)
- [Project structure](#project-structure)
- [Credits](#credits)

---

## Features

| | |
|---|---|
| **Hears the meeting without joining** | Captures your PC's speaker output (the other people) and your microphone (you). Works with Zoom, Teams, Google Meet, Slack, phone apps, or anything else that plays through your PC. No bot joins the call. |
| **Answers in real time** | Detects questions as they're asked and streams a suggested answer, often before the speaker has finished. |
| **Interview & Casual modes** | **Interview**: you're the candidate, and you get polished first-person answers, with STAR (situation, task, action, result) for behavioral questions and precise technical answers. **Casual**: short, natural replies for everyday chats and calls. |
| **Your choice of AI** | Claude, ChatGPT, Gemini, or any OpenAI-compatible service such as Ollama, LM Studio or OpenRouter. Add several accounts and switch from a dropdown. |
| **Picks a working model for you** | Paste an API key and the app tests the available models, picks the fastest one that answers, and keeps backups ready. |
| **Learns from your meetings** | Each meeting is summarized and saved to a local memory, so later answers can use what was said before. |
| **Knows your material** | Upload PDFs, text files or notes (pricing, product sheets, FAQs, bios) for it to draw on. |
| **Hidden from screen sharing** | The window doesn't appear in screen shares or recordings, so you can present safely. |
| **Editable history** | Fix or delete any meeting title, summary, transcript line, or question and answer. |
| **One-click reset** | Wipe everything back to a fresh install, protected by two confirmations. |

---

## How it works

Speech-to-text runs on your computer. Only the text needed for an answer is sent to the AI account you choose.

```mermaid
flowchart LR
    subgraph PC["Your PC"]
        direction LR
        A["Meeting audio<br/>(speaker output)"] -->|"Them"| C["Audio capture"]
        B["Your microphone"] -->|"Me"| C
        C --> D["Local speech-to-text<br/>(faster-whisper)"]
        D --> E["Live transcript"]
        E --> F{"Was a question<br/>asked?"}
        M[("Local memory<br/>past meetings, notes, docs")] --> P["Build the prompt"]
        F -->|"Yes, or you press<br/>Ctrl+Alt+Space"| P
    end
    P --> AI["Your AI account<br/>Claude · ChatGPT · Gemini"]
    AI -->|"streamed answer"| W["Answer card<br/>in the app window"]
```

### From question to answer

The app doesn't wait for a full sentence before it starts working. It checks for a question at every short pause and keeps a backup AI request ready in case the first one stalls.

```mermaid
sequenceDiagram
    autonumber
    participant Them as Other person
    participant App as Meeting Companion
    participant AI as AI account
    Them->>App: "How would you fix a traffic drop after a site migration…"
    Note over App: Short pause: a quick transcription<br/>spots a likely question
    App->>AI: Early answer request
    AI-->>App: Draft answer streams in (labelled "Early guess")
    Them->>App: "…and what would you check first?"
    Note over App: End of question: full, accurate transcription
    App->>AI: Final answer request
    alt No words after about 1.3 s
        App->>AI: Backup request to another model
    end
    AI-->>App: Final answer streams in, highlighted as the latest
```

---

## Quick start

### Requirements

| | |
|---|---|
| **Operating system** | Windows 10 version 2004 or later, or Windows 11 |
| **Python** | [Python 3.12](https://www.python.org/downloads/), installed for the current user (the installer's default) |
| **AI account** | An API key from at least one provider ([see below](#add-an-ai-account)), or a local model through Ollama or LM Studio |
| **Disk space** | About 1 GB for the Python packages and speech models |

### Install and run

**The easy way: use the installer (recommended).** [**Download `Ultimator-Meeting-Companion-Setup.exe`**](https://github.com/afzalwasfi/ultimator-meeting-companion/releases/latest) from the Releases page (about 350 MB) and run it. It installs a standalone app, with Python and the speech models built in, so nothing else is needed. It doesn't ask for admin rights, adds Desktop and Start-menu shortcuts, and can be removed from **Windows Settings → Apps**. Every install starts fresh, with no meetings, settings or accounts.

| After installing | Location |
|---|---|
| Program | `%LOCALAPPDATA%\Programs\Ultimator Meeting Companion\` |
| Your meetings, notes and settings | `%LOCALAPPDATA%\Ultimator Meeting Companion\data\` (kept across updates. The uninstaller asks whether to delete them) |
| API keys | Windows Credential Manager |

**From source** (for developers):

```mermaid
flowchart TD
    A["Download or clone<br/>this repository"] --> B["Double-click<br/><b>Start Ultimator Meeting Companion.bat</b>"]
    B --> C{"First run?"}
    C -->|"Yes"| D["Creates a private Python environment<br/>and installs the packages (a few minutes)"]
    C -->|"No"| E
    D --> E["The app window opens on the<br/>right edge of your screen"]
    E --> F["Settings → <b>+ Add account</b><br/>and paste an API key"]
    F --> G["The app tests the models and<br/>picks the fastest one that works"]
    G --> H["Ready. Click <b>Start listening</b>"]
```

1. **Get the code.** Click **Code → Download ZIP** and extract it, or clone it:
   ```bash
   git clone https://github.com/<your-account>/ultimator-meeting-companion.git
   ```
2. **Start it.** Double-click **`Start Ultimator Meeting Companion.bat`**. The first launch sets everything up automatically and takes a few minutes. Later launches take a few seconds.
3. **Add an AI account** in the **Settings** tab, as described in the next section.
4. **Fill in "About you"** in Settings: your role, company, products and how you like to answer. This makes the answers much more useful.

### Add an AI account

Go to **Settings → + Add account**, choose a provider and paste your key.

| Provider | Where to get a key |
|---|---|
| **Claude** (Anthropic) | [console.anthropic.com](https://console.anthropic.com) → API Keys |
| **ChatGPT** (OpenAI) | [platform.openai.com](https://platform.openai.com/api-keys) → API keys |
| **Gemini** (Google) | [aistudio.google.com](https://aistudio.google.com/apikey) → Get API key |
| **OpenAI-compatible** | Ollama (`http://localhost:11434/v1`, no key needed), LM Studio, OpenRouter, and similar |

When you paste a key, the app **tests the models on it and selects the fastest one that actually answers**, keeping others as backups. You can still choose a model yourself.

- **Keys are stored safely:** in Windows Credential Manager, never in a file.
- **Model failures are handled for you:** if a model is retired or runs out of quota mid-meeting, the app switches to a backup.

> [!TIP]
> Free tiers, such as Gemini's, can take 1–7 seconds to start answering and have daily limits. A paid key gives consistent answers in under 2 seconds.

---

## Using it in a meeting

1. **Join your meeting** as usual, in any app.
2. **Pick a mode:** **Interview** or **Casual**, just under the meeting name ([see below](#interview-and-casual-modes)).
3. **Click Start listening.** The pill turns red and shows a timer while it's recording.
4. **Watch for answers.** With **Auto** on, a suggested answer appears whenever someone asks a question. The newest answer is highlighted, and early drafts are labelled *Early guess*.
5. **Ask anything.** Type in the bottom box to ask about this meeting or a past one. Use the lightning button to answer whatever was just said.
6. **Click Stop & save.** The meeting is summarized and added to memory.

### Interview and Casual modes

```mermaid
flowchart LR
    Q["Question heard"] --> M{"Mode"}
    M -->|"Interview"| I["Answer as the candidate<br/>STAR for behavioral questions<br/>precise technical answers"]
    M -->|"Casual"| C["Short, natural reply<br/>+ a follow-up question"]
    I --> SI["Interview summary:<br/>questions asked, how you did,<br/>what to prepare, next steps"]
    C --> SC["Meeting summary:<br/>key points, decisions,<br/>action items"]
```

| | Interview | Casual |
|---|---|---|
| **"Them" is** | The interviewer, with you as the candidate | Anyone: friends, colleagues, clients |
| **Answers** | First person and confident. Behavioral questions use STAR, technical questions get a clear answer plus an example and a trade-off, and you get suggested questions to ask back | 1–2 relaxed sentences in your voice, often with a follow-up question. No bullet points unless you need facts |
| **Made-up details** | Never stated as fact. Anything not in your profile or notes appears in **[brackets]**, such as *"conversions rose [by X%]"*, so you can swap in your real story | Not applicable |
| **Summary** | Questions asked and how you answered, what went well, what to prepare next, facts about the company and role, next steps | Key points, decisions, action items, facts to remember |

- **Switching mid-meeting:** the new mode applies from the next answer.
- **Memory list:** interviews are tagged **Interview**.
- **Your own answer style:** each mode has one, under Settings → About you.

> [!TIP]
> Before an interview, add your résumé and the job description in **Memory → Add note**. Interview answers then use your real experience instead of [placeholders].

### Keyboard shortcuts

| Shortcut | What it does |
|---|---|
| <kbd>Ctrl</kbd> + <kbd>Alt</kbd> + <kbd>Space</kbd> | Answer what was just asked, right now |
| <kbd>Ctrl</kbd> + <kbd>Alt</kbd> + <kbd>H</kbd> | Show or hide the window |
| <kbd>←</kbd> <kbd>→</kbd> | Switch between the Live, Memory and Settings tabs when a tab is focused |

You can change both global shortcuts in Settings. Changes apply after a restart.

---

## Memory: how it learns

```mermaid
flowchart LR
    A["Meeting ends<br/>(Stop & save)"] --> B["AI writes a summary:<br/>decisions, action items, key facts"]
    B --> C["Summary and transcript are<br/>indexed on your PC"]
    D["Your uploaded docs<br/>and notes"] --> C
    C --> E[("Local memory")]
    E -->|"most relevant snippets"| F["Future answers"]
```

Everything in memory is searched with a small embedding model that runs on your PC. When a question comes in, only the few most relevant snippets are added to the prompt.

Open the **Memory** tab to:

- **Browse past meetings:** read the summary, the Q&A and the full transcript.
- **Teach it about you:** upload files (PDF, TXT, MD, CSV, JSON) or write quick notes.
- **Remove anything:** delete a document, a note or a whole meeting.

### Editing past meetings

Open a meeting in the Memory tab, then:

| To change | Do this |
|---|---|
| Title or summary | Click the pencil next to the title |
| A question and answer | Use the pencil or bin on that card |
| A transcript line | Use the pencil or bin on that line. In the editor, <kbd>Enter</kbd> saves and <kbd>Esc</kbd> cancels |
| The whole meeting | Click **Delete** at the bottom |

Edits take effect in memory a few seconds after you save, so future answers use your corrected version. A meeting that's still recording can't be edited until you stop it.

---

## Privacy and your data

```mermaid
flowchart LR
    subgraph LOCAL["Stays on your PC"]
        direction TB
        L1["Audio (never saved or uploaded)"]
        L2["Transcripts and summaries"]
        L3["Memory: meetings, docs, notes"]
        L4["Settings"]
        L5["API keys (Windows Credential Manager)"]
    end
    subgraph SENT["Sent to the AI account you choose"]
        direction TB
        S1["The last few minutes of transcript"]
        S2["A few relevant memory snippets"]
        S3["Your 'About you' profile"]
    end
    LOCAL -. "only what's needed<br/>for each answer" .-> SENT
```

- **Speech recognition runs locally.** Audio never leaves your computer.
- **Invisible when you share your screen.** In Zoom, Teams, Google Meet, Slack, Discord, OBS and screenshots, viewers see whatever is behind the window while you still see it. This is done by Windows itself, so it works in every app. Its dropdowns and confirmation boxes are hidden too, and the taskbar icon is removed so a full-screen share doesn't show it. Minimizing tucks the app into a thin strip on the screen edge, which is also invisible to viewers: hover over it and click to bring the window back, or press <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>H</kbd>. It *can't* hide from a phone camera pointed at your monitor, or from hardware (HDMI) capture devices.
- **The local server is private.** It only listens on `127.0.0.1` and needs a random token that changes every launch, so websites in your browser can't read it.
- **Your data lives in `data/` when running from source,** which is excluded from Git by `.gitignore`. Don't commit it: it holds your meetings. The installed app keeps it in `%LOCALAPPDATA%\Ultimator Meeting Companion\data\`. The installer itself contains no personal data.

> [!IMPORTANT]
> Recording laws vary by country and state. Some places require everyone's consent before a conversation is recorded or transcribed. Check what applies to you.

---

## Settings

| Setting | What it controls |
|---|---|
| **AI accounts** | Add, test, remove or switch providers. The dropdown at the top right picks the active one. |
| **About you** | Your role, experience and goals, plus a separate answer style for **Interview** and **Casual** mode. |
| **Audio** | Whether to capture the other side, your mic or both; which microphone to use; and *Echo guard* for laptop speakers. |
| **Speech model** | `tiny.en` (fastest), `base.en` (default) or `small.en` (most accurate). Use `base` or `small` for languages other than English. |
| **Vocabulary** | Names and jargon to help speech recognition, separated by commas. |
| **Early answers** | Start answering while they're still talking. Fastest, but uses about one extra AI request per question. |
| **Window** | Hide from screen sharing, and keep on top. |
| **Context and memory** | How many minutes of live transcript, and how many memory snippets, go into each answer. |

---

## Resetting the program

**Settings → Reset program** returns the app to a fresh install. Deleted data can't be recovered.

```mermaid
flowchart TD
    A["Click <b>Reset everything…</b>"] --> B{"Are you sure?"}
    B -->|"No"| X["Cancelled. Nothing deleted"]
    B -->|"Yes, continue"| C["A random 4-digit code is shown"]
    C --> D{"Type the code"}
    D -->|"Wrong, expired<br/>or cancelled"| X
    D -->|"Matches"| E["<b>Yes, reset everything</b>"]
    E --> F["Deleted: meetings, transcripts, Q&A,<br/>notes, docs, settings, AI accounts,<br/>saved API keys and the log"]
    F --> G["App reopens as if newly installed"]
```

- The code is checked by the app's local server, works only once, and expires after 3 minutes.
- Reset is blocked while a meeting is recording.

---

## Building the installer

```mermaid
flowchart LR
    A["collect_models.py<br/>speech + memory models"] --> B["PyInstaller<br/>standalone app folder"]
    B --> C["Inno Setup<br/>single Setup.exe"]
```

1. Run the app from source once, so the `.venv` exists.
2. Install Inno Setup 6: `winget install JRSoftware.InnoSetup`
3. Double-click **`packaging\build_installer.bat`**. It takes about 10 minutes and creates `packaging\output\Ultimator Meeting Companion Setup.exe`, about 350 MB.

**How the installed app stays fast:**
- **It starts from a folder, not a single self-unpacking file.** The window appears in about 2 seconds.
- **It shows a loading screen while it starts.**
- **It loads the speech models in the background,** so **Start listening** is instant.

Opening it a second time brings the existing window to the front.

**Self-test:** to check that every part loads on a PC, run `"Ultimator Meeting Companion.exe" --selftest report.txt`.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| **Windows says "Windows protected your PC" when I run the installer** | The installer isn't code-signed, so Windows SmartScreen shows an "unknown publisher" warning for any new download. Click **More info → Run anyway**. The full source is in this repository if you'd rather review it or [build the installer yourself](#building-the-installer). |
| **The window doesn't open** | Check `data/app.log`. Make sure Python 3.12 is installed for the current user, then delete `.venv` and start again to reinstall. |
| **No "Them" audio** | Play something through your speakers or headset and check the *Them* meter. Your meeting app must use the default Windows output device. |
| **My own voice shows as "Them"** | Use headphones, or turn on *Echo guard* in Settings. |
| **"Transcription is falling behind"** | Switch **Speech model** to `tiny.en`. |
| **Answers are slow** | Usually a free-tier AI key. Use a paid key, or turn on *Early answers*. |
| **"Quota used up"** | The free daily limit is used up. The app switches to a backup model automatically, or you can add another account. |
| **The window appears in my screen share** | This needs Windows 10 version 2004 or later. Check that *Hide from screen sharing* is on in Settings. |
| **Where did the window go when I minimized it?** | It tucks into a thin red strip on the nearest screen edge. Hover over the strip to slide it out, and click to bring the window back. The strip is hidden from screen sharing too. <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>H</kbd> or the Desktop shortcut also bring the window back. To get a normal taskbar icon instead, untick *Also hide its taskbar icon* in Settings. |
| **A hotkey does nothing** | Another app may already use that combination; the status line says so at launch. Pick a different one in Settings. |

---

## Project structure

```text
.
├── Start Ultimator Meeting Companion.bat   # one-click setup + launch
├── requirements.txt
├── app/
│   ├── main.py          # entry point: local server + app window
│   ├── audio.py         # speaker (loopback) + microphone capture, voice detection
│   ├── transcriber.py   # local speech-to-text (faster-whisper)
│   ├── assistant.py     # question detection, answering, meeting summaries
│   ├── llm.py           # Claude / OpenAI / Gemini providers, model auto-select, backups
│   ├── memory.py        # SQLite + local embeddings: meetings, notes, docs
│   ├── config.py        # settings + API keys (Windows Credential Manager)
│   ├── server.py        # local API + live updates for the UI
│   ├── window.py        # always-on-top, hide-from-screen-share, icon
│   ├── hotkeys.py       # global keyboard shortcuts
│   └── static/          # UI (HTML, CSS, JS) and app icon
├── packaging/
│   ├── build_installer.bat  # one-click: models → standalone app → Setup.exe
│   ├── collect_models.py    # bundles the speech + memory models (offline use)
│   ├── ultimator.spec       # PyInstaller recipe
│   ├── installer.iss        # Inno Setup script (shortcuts, uninstall, WebView2 check)
│   └── launch.py            # entry point for the packaged app
├── docs/screenshots/
└── data/                # created at first run, private, not in Git
```

**Built with:** Python, FastAPI, pywebview (WebView2), faster-whisper, fastembed, PyAudioWPatch, SQLite, and the Anthropic, OpenAI and Google GenAI SDKs.

---

## Credits

<div align="center">

**Ultimator Meeting Companion** · Made by **Afzal**

Released under the [MIT License](LICENSE).

</div>
