# Talk to your Archiware P5 server with AI

Ask your P5 server questions in your own language, and let an AI assistant help you set up, run and check P5: "Did last night's backup succeed?", "Archive this folder", "Restore that file to my desktop", "How do I set up a tape library?".

There are two ways to connect an AI assistant to P5:

- **P5 MCP Server** is an integration: an extension for Claude Desktop that gives the AI a set of tools for P5.
- **[P5 AI Basics](P5-AI-Basics)** is a starting aid: a folder with instructions for AI apps that can run commands on your computer, such as Codex or Claude Code. There is nothing to install.

> **Preview release – requires Archiware P5 8.1 or later.**
> The P5 MCP Server and P5 AI Basics are new. For now, please do not use them in production environments; try them with a P5 test system. Earlier P5 versions are not supported.

## Which way is right for you?

**Choose the P5 MCP Server** if you use Claude Desktop. The extension is made for it.

**Choose P5 AI Basics** in these cases:

- You use another AI app, such as Codex or Claude Code.
- You first want to gain some experience with talking to P5 this way, without installing anything.

You can switch at any time. Nothing has to be changed in P5 for either way.

## Install the P5 MCP Server in Claude Desktop

You need P5 8.1 or later, Claude Desktop on macOS or Windows, and internet access during installation. You do not need to install Python.

1. Download `archiware-p5-<version>.mcpb` from the [Releases](https://github.com/archiware/p5-ai/releases) page and double-click it. If that does not work, for example on Windows, open the settings of Claude Desktop, go to **Desktop app** → **Extensions** and drag the file onto that page.
2. Click **Install** and confirm.
3. On a Mac, macOS may offer to install the command line developer tools. Click **Cancel**, the extension does not need them.
4. Click **Configure**, enter the address, port, user and password of your P5 server, and save.
5. Set the switch to **Enabled**.
6. Start a new chat and ask, for example: "What is the status of my P5 server?"

## Start with P5 AI Basics

You need P5 8.1 or later and an AI app that can run commands on your computer, such as Codex in the ChatGPT desktop app or the Code area of Claude Desktop (Claude Code). Your P5 server is in your own network, and only commands on your computer can reach it. A chat in the web browser runs at the provider and cannot reach your network, and the normal chat in Claude Desktop or the ChatGPT app cannot run commands. If you start P5 AI Basics there, the AI tells you to switch. The example uses Codex.

1. Download `P5-AI-Basics.zip` from the [Releases](https://github.com/archiware/p5-ai/releases) page and unpack it, or use the folder [P5-AI-Basics](P5-AI-Basics) from this repository.
2. In your AI app, open the folder `P5-AI-Basics` as a project and enter: "Read P5-AI-Basics.md and start."
3. The AI opens a terminal window with the login script. Enter the address of your P5 server, the user and the password. If no window opens, run the script yourself in this folder:
   - macOS and Linux: `bash p5-connect.sh`
   - Windows: `powershell -ExecutionPolicy Bypass -File p5-connect.ps1`
4. When the script shows "Connected to P5", tell the AI that you are connected.

The login is stored in plain text in the file `.p5netrc` in your home folder, readable only by you. The rules for the AI are written in the instructions. What the AI can reach on your computer depends on the app and what you allow there.

## What both ways have in common

- **Knowledge from your own P5.** The AI reads the manual, the GUI pages and the rules for helping you from your P5 server, for exactly the version you run.
- **Facts from your own P5.** Jobs, pools, plans, licenses and files come from the P5 REST API.
- **Your yes before changes.** Before the AI creates, changes, starts or deletes anything, it is instructed to tell you in P5's words what will happen and to wait for your answer. Where P5 offers it, the AI first has the change prepared and shows you what P5 says it will do.
- **Links into the P5 GUI.** Where you set something up in the GUI, the AI gives you a link to the right page and names the button.
- **No access from the internet needed.** Your P5 server only has to be reachable from the computer where the AI app runs.
- **What reaches the AI provider.** The answers from P5 that the AI reads: file and folder names, job logs, configuration.
- **Your P5 user decides what is possible.** The AI logs in as a P5 user, for example `admin`. What that user may not do, the AI cannot do either.

## How the P5 MCP Server works

The server is a small Python program ([server.py](server.py)). It offers P5 to the AI as a set of tools through the Model Context Protocol (MCP) and talks to P5 only through its REST API.

- **Rules built into the program:**
  - The AI must read P5's knowledge before it can change anything.
  - Every tool is marked as reading, changing or destructive, so that your app can ask you accordingly.
  - Changes that P5 prepares can be started only by the session that prepared them.
  - Paths and IDs are checked before they reach P5.
- **Reach:** Through these tools the AI reaches only P5. What else it can reach depends on the app and what you allow there.
- **Password:** Claude Desktop keeps the password of the extension in the secure storage of your system.

## For developers

**Build the extension.** This needs Node.js. The result is `mcpb/archiware-p5-<version>.mcpb`.

```bash
mcpb/build.sh
```

**Run the server without the extension**, for example in Claude Code. This needs Python 3.10 or later.

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.txt
```

Then add the server to the MCP configuration of your app:

```json
{
  "mcpServers": {
    "archiware-p5": {
      "command": "/path/to/p5-ai/venv/bin/python",
      "args": ["/path/to/p5-ai/server.py"],
      "env": {
        "P5_HOST": "p5.example.local",
        "P5_PORT": "8000",
        "P5_USER": "admin",
        "P5_PASSWORD": "your password"
      }
    }
  }
}
```

In this case the password is stored in plain text in the configuration file of the app. The server is tested with Claude Desktop and Claude Code. Other apps with MCP support should work but are not tested.

**Log the tool calls.** Set `P5_CALL_LOG` to a file name, and the server writes every tool call to that file.

## Not covered

- **AI chats in the web browser** (claude.ai, chatgpt.com) cannot reach a P5 server in your network. Both ways need an AI app that runs on your computer.
- **P5 before 8.1** has no knowledge in the REST API. The AI would have to rely on its own memory about P5, which these ways avoid.

## License

MIT, see [LICENSE](LICENSE).
