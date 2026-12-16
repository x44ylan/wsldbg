# wsldbg

Debug Linux ELF binaries in **WSL2** from **Binary Ninja on Windows**.

```mermaid
flowchart LR
    subgraph Windows
        BN[Binary Ninja] --> W[wsldbg]
    end
    subgraph WSL2
        S[lldb-server or gdbserver] --> E[ELF process]
    end
    W <-->|localhost| S
```

## Install

1. In Ubuntu on WSL2, run `sudo apt install python3 lldb`.
2. Close Binary Ninja and extract the ZIP into `%APPDATA%\Binary Ninja\plugins`.

## Debug

Open an ELF → **Plugins → WSL Debugger → Debug in WSL**.
