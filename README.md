# proxy-pulse

CLI utility for checking HTTP, HTTPS, SOCKS4 and SOCKS5 proxies, measuring latency, and rotating local traffic through the nodes that respond.

## Features

- Asynchronous checks with a configurable concurrency limit
- Latency measurement against a target URL
- External IP detection and a basic real-IP leak check
- Live terminal table and a short summary after the run
- Export of working proxies
- Local rotator on `127.0.0.1` with `round-robin` or `fastest` strategy
- HTTP forwarding and HTTPS `CONNECT` tunnelling

## Requirements

- Python 3.11 or newer

## Installation

```bash
python -m venv .venv
```

Windows:

```powershell
.venv\Scripts\activate
pip install -r requirements.txt
copy proxies.example.txt proxies.txt
```

Linux / macOS:

```bash
source .venv/bin/activate
pip install -r requirements.txt
cp proxies.example.txt proxies.txt
```

Replace the example entries in `proxies.txt` with servers you are allowed to use.

## Usage

```bash
python main.py --help
python main.py check --help
python main.py serve --help
```

Check a list and save working proxies:

```bash
python main.py check -f proxies.txt -t https://api.ipify.org?format=json -c 50 --timeout 8 -o alive.txt
```

| Flag | Default | Meaning |
| --- | --- | --- |
| `--file`, `-f` | required | Input proxy list |
| `--target`, `-t` | `https://api.ipify.org?format=json` | Probe URL |
| `--timeout` | `8` | Seconds per proxy |
| `--threads`, `-c` | `50` | Concurrent checks |
| `--max-ping` | unset | Treat slower proxies as dead |
| `--output`, `-o` | unset | Save alive proxies |

Supported list formats:

```text
http://ip:port
https://ip:port
socks5://user:pass@ip:port
user:pass@ip:port
ip:port
```

Bare `ip:port` lines are checked as both HTTP and SOCKS5. Empty lines, `#` comments and duplicates are ignored.

Start the local rotator after a successful check:

```bash
python main.py serve -f proxies.txt --port 8080 --strategy round-robin
```

Then send traffic through it:

```bash
curl -x http://127.0.0.1:8080 https://api.ipify.org?format=json
```

`--strategy fastest` always picks the alive proxy with the lowest measured latency. If an upstream connection fails, that proxy is removed from the pool and the request is retried on another node.

## Project layout

```text
proxy-pulse/
├── src/
│   ├── models.py
│   ├── parsers.py
│   ├── checker.py
│   ├── rotator.py
│   └── ui.py
├── proxies.example.txt
├── main.py
├── requirements.txt
├── LICENSE
└── README.md
```

## License

MIT. See [LICENSE](LICENSE).

Use this tool only with proxy servers you own or are authorised to test.
