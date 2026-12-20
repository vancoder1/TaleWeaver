# TaleWeaver

TaleWeaver is an AI-driven, text-based adventure game where your imagination leads the way. You set up a character and a world, write what you do, and the game master tells the story that follows, remembering what happened along the way.

## 🌟 Features

- **Dynamic Storytelling**: Experience narratives that evolve based on your decisions, making each playthrough unique.
- **Long Stories**: Old events are folded into a summary, so the game master remembers them without running out of room.
- **Your Language**: Play in English, Russian, Chinese, Japanese, French or German.
- **Customizable Worlds**: Set the stage for your adventures with customizable world settings and parameters.
- **Saved Stories**: Every story is saved as you play and can be picked up later.

## 🖥️ System Requirements

### Minimum Requirements:
- **Python**: Version 3.13
- **RAM**: 4GB
- **Free Disk Space**: 500MB

### Recommended Requirements:
- **Python**: Version 3.13
- **RAM**: 8GB or more
- **Free Disk Space**: 1GB

#### Notes:
- **OS**: Compatible with Windows, Linux, and macOS.

## 🚀 Installation

### Prerequisites

1. **Python 3.13**: Ensure Python is installed on your system. You can download it from [python.org](https://www.python.org/).

2. **Miniconda**: Ensure Miniconda is installed. Don't forget to check `Add to PATH` during installation. Download it here [Miniconda](https://docs.anaconda.com/free/miniconda/index.html).

### Steps

1. **Clone the Repository**:
    ```sh
    git clone https://github.com/vancoder1/TaleWeaver.git
    cd TaleWeaver
    ```

2. **Install everything using install_windows.bat**:
    ```sh
    .\install_windows.bat
    ```

3. **Wait for the installation to complete**.

## 📖 Usage

1. **Start the Application**:
    ```sh
    .\start_server_windows.bat
    ```
    On other systems, run `pip install -r requirements.txt` once, then `python -m taleweaver` from the project folder. TaleWeaver opens in your browser.

2. **Add your Groq API key**: get one at [console.groq.com](https://console.groq.com/keys) and put it in **Game master**. On a small phone that tab is under the **…** menu next to the others. It's saved to `config/settings.json`, which git ignores, so it never gets pushed.

3. **Set up your character** in **Character**: a name and a backstory.

4. **Begin Your Adventure**: in the **Library**, give the story a name, describe the world and press **Start a new story**. Write what you do on **Story**, or press **Continue** to let the story move on.

5. **Come back later**: pick a saved story in the **Library** and press **Load**.

## 🛠️ Development

```
config/config.json    default settings, your changes go to config/settings.json
taleweaver/
  __main__.py         starts logging and the web UI
  config.py           reads the defaults and your settings
  game.py             the rules: character, story, translation, memory
  story.py            saving and loading a story
  storyteller.py      talks to Groq
  ui.py               the Gradio screen
  ui.css              its look: one column, a book font for the story
data/chats/           your saved stories
logs/                 logs
```

## 🤝 Contributing

Contributions are welcome! If you have ideas, suggestions, or bug reports, feel free to open an issue or submit a pull request.

## 📜 License

This project is licensed under the [MIT License](LICENSE).

## 🙏 Acknowledgements

- [GROQ](https://groq.com) for providing the core AI models.

## 📬 Contact

For any questions or feedback, please open an issue on this repository or reach out to `ivanzaporozhets25@gmail.com`.
