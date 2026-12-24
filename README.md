# TaleWeaver

TaleWeaver is an AI-driven, text-based adventure game where your imagination leads the way. You set up a character and a world, write what you do, and the game master tells the story that follows, remembering what happened along the way.

## 🌟 Features

- **Dynamic Storytelling**: Experience narratives that evolve based on your decisions, making each playthrough unique.
- **Offline or Online**: Play on your own PC with [Ollama](https://ollama.com), or use a free online provider: Google AI Studio, NVIDIA or Cloudflare.
- **Long Stories**: Old events are folded into chapters and a list of story facts, like who died and what you carry, so the game master remembers them without running out of room. The facts sit right under the story, where you can fix them.
- **Your Language**: The game and its menus come in English, Russian, Ukrainian, Spanish, Portuguese, French, German, Italian, Chinese, Japanese and Korean. TaleWeaver picks your browser's language, and you can switch it in **Settings**. Stories are translated with Google Translate, and by the game master's model when Google can't be reached.
- **Bring Your Stories**: Import character cards (the PNG pictures with a character inside), SillyTavern chats, KoboldAI saves, NovelAI scenarios and lorebooks, and AI Dungeon story cards.
- **Play in a Book**: Add a book as EPUB, FB2, PDF, DOCX, TXT and more, and play your own story in its world. Every turn the game master gets the passages that fit the moment.
- **Second Chances**: Retry a reply and go back and forth between the versions, undo a turn, edit any line, or start a new story from any reply.
- **Customizable Worlds**: Set the stage for your adventures with customizable world settings and parameters.
- **Dice**: Turn on dice in **Settings** and a roll decides if something risky works, instead of the game master.
- **Saved Stories**: Every story is saved as you play and can be picked up later.

## 🖥️ System Requirements

### Minimum Requirements:
- **RAM**: 4GB
- **Free Disk Space**: 500MB

### Recommended Requirements:
- **RAM**: 8GB or more
- **Free Disk Space**: 1GB

### To Play Offline:
- **GPU**: 8GB of video memory, like an RTX 4060. It runs on less, just slower.
- **Free Disk Space**: 7GB more for the model

#### Notes:
- **OS**: Compatible with Windows, Linux, and macOS.

## 🚀 Installation

### Prerequisites

You don't need Python, Git or anything else. The start script installs what is missing the first time you run it.

1. **Ollama** (to play offline): install it from [ollama.com](https://ollama.com) before you start, the start script downloads the model for you.

### Steps

1. **Get TaleWeaver**: on [the GitHub page](https://github.com/vancoder1/TaleWeaver) press **Code** > **Download ZIP** and unzip it, or clone it:
    ```sh
    git clone https://github.com/vancoder1/TaleWeaver.git
    cd TaleWeaver
    ```

2. **Run the start script** from the TaleWeaver folder:
    - **Windows**: double-click `start_windows.bat`. If SmartScreen stops it, press **More info** > **Run anyway**.
    - **macOS**: double-click `start_macos.command`. Gatekeeper blocks files from the internet the first time, so then go to **System Settings** > **Privacy & Security** and press **Open Anyway**. Or run `xattr -dr com.apple.quarantine .` once in Terminal from the TaleWeaver folder, so the update script opens too.
    - **Linux**: run `bash start.sh`.

3. **Wait for the first start to finish**. It installs [uv](https://docs.astral.sh/uv/), Python 3.13 and the requirements, and downloads the offline model if Ollama is installed. Next starts take a few seconds.

## 📖 Usage

1. **Start the Application**: run the same start script again. TaleWeaver opens in your browser.

2. **Pick a game master** in **Settings**. On a small phone that tab is under the **…** menu next to the others.
    - **Ollama** is the default and runs on your PC, no key and no limits. Keep Ollama running while you play.
    - Or pick an online provider, put in its free API key and press **Save AI settings**:

    | Provider | Free key | Free limit |
    |---|---|---|
    | Google AI Studio | [aistudio.google.com](https://aistudio.google.com/apikey) | the most turns a day |
    | NVIDIA | [build.nvidia.com](https://build.nvidia.com) | the smartest models, 40 turns a minute |
    | Cloudflare | [dash.cloudflare.com](https://dash.cloudflare.com), put your account ID in the server address | about 200 turns a day |

    Google's free tier may use what you send to improve its models. Keys are saved to `config/settings.json`, which git ignores, so they never get pushed.

3. **Make your characters** in **Characters**: a name, a backstory and a picture if you like. Each story keeps the character it was started with.

4. **Begin Your Adventure**: in the **Library**, give the story a name, describe the world, pick who you play as and press **Start a new story**. Write what you do on **Story**, or press **Continue** to let the story move on.

5. **Fix what it remembers** in **Memory**: the story facts and chapters the game master keeps, and a note it gets with every turn, like "keep it grim", and world notes that come up when their words do, like a city or a god.

6. **Come back later**: pick a saved story in the **Library** and press **Load**. There you can also copy, rename, delete, download and import stories.

7. **Bring stories from other apps**: **Import a story or a card** in the **Library** takes TaleWeaver saves, character cards (the PNG pictures with a character inside, JSON and CHARX, like the ones on chub.ai), SillyTavern chats (`.jsonl`), KoboldAI saves and NovelAI scenarios. A card becomes a story with that character in it, and you still play your own. **Import world notes** in **Memory** adds SillyTavern World Info, NovelAI lorebooks and AI Dungeon story cards to the story, and **Import a card** in **Characters** makes a card your character. **Download card** saves your character as a card other apps can open.

8. **Play in the world of a book**: open **Books** in the **Library**, press **Add a book** and start a new story with it. It takes TXT, EPUB, FB2, PDF, DOCX, ODT, RTF, HTML and Markdown, up to 100 MB. Convert MOBI and AZW3 to EPUB first, for example with [Calibre](https://calibre-ebook.com). Books that are copy-protected or only scanned pictures can't be read. The book works best in English or in the language of your story. It stays on your PC, but an online provider gets the passages sent with each turn.

9. **Update TaleWeaver**: run `update_windows.bat`, `update_macos.command` or `bash update.sh`. It uses git if you cloned, or downloads the latest version from GitHub if you didn't. Your stories and settings are kept, and the next start installs any new requirements.

## 🛠️ Development

```
start_windows.bat     installs what is missing and starts the game
start_macos.command   the same for macOS, double-click it
start.sh              the same for Linux, and what the macOS one runs
update_windows.bat    updates TaleWeaver, the macOS and Linux ones are update_macos.command and update.sh
config/config.json    default settings, your changes go to config/settings.json
taleweaver/
  __main__.py         starts logging and the web UI
  config.py           reads the defaults and your settings
  book_formats.py     reading book files
  books.py            keeping books and finding the passages that fit
  character.py        saving and loading characters and their pictures
  formats.py          reading character cards, lorebooks and other apps' saves
  game.py             the rules: character, story, translation
  locales/            the interface's words, one file per language
  memory.py           story facts and chapters, the long-term memory
  story.py            saving and loading a story
  texts.py            picks the words from locales/ for the player's language
  storyteller.py      talks to Ollama or an online provider
  ui.py               the Gradio screen
  ui.css              its look: one column, a book font for the story
  update.py           the update scripts run this
data/chats/           your saved stories
data/books/           your books
logs/                 logs
```

## 🤝 Contributing

Contributions are welcome! If you have ideas, suggestions, or bug reports, feel free to open an issue or submit a pull request.

## 📜 License

This project is licensed under the [Apache License 2.0](LICENSE).

## 🙏 Acknowledgements

- [Ollama](https://ollama.com) for running the models on your own PC.
- [Google AI Studio](https://aistudio.google.com), [NVIDIA](https://build.nvidia.com) and [Cloudflare](https://developers.cloudflare.com/workers-ai) for their free AI models.

## 📬 Contact

For any questions or feedback, please open an issue on this repository or reach out to `ivanzaporozhets25@gmail.com`.
