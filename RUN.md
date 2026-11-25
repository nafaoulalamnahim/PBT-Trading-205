# How to run the service

Every command is on its own line. Run one, wait for it to finish, then run the next.

There are two places the project runs:

- **On the Mac**, for building and testing. Address: http://localhost:8000
- **On the Oracle server**, for everyone else. Address: https://pbt-trading.tech

## 1. Run it on the Mac

Open Terminal and go to the project folder:

    cd ~/Downloads/"PBT205_Prototype 2"

Turn on the Python environment:

    source .venv/bin/activate

Start everything (RabbitMQ, the exchange, the live price feed, the tracker and the website):

    python3 start.py

Open http://localhost:8000 in a browser.

To stop it, click the Terminal window and press Ctrl+C.

First time only, before the steps above:

    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt

Docker Desktop has to be open, because RabbitMQ runs inside Docker.

## 2. Run it on the server

### Log in

    ssh -i ~/Downloads/ssh-key-2026-11-18.key ubuntu@140.238.195.121

The prompt changes to `ubuntu@pbt-205:~$`. Go to the project:

    cd ~/pbt205

### Start the site

    docker compose up -d

Wait one minute, then open https://pbt-trading.tech

### Check it is running

    docker compose ps

All six services should say "Up": rabbitmq, exchange, feed, tracker, web and caddy.

### Stop the site

    docker compose stop

Accounts and trades are kept.

### Leave the server

    exit

## 3. Put new code on the server

Run these on the Mac, not on the server.

Copy the project up (one long line):

    rsync -az --exclude .git --exclude data --exclude logs --exclude __pycache__ --exclude node_modules --exclude venv --exclude .venv -e "ssh -i ~/Downloads/ssh-key-2026-11-18.key" ~/Downloads/"PBT205_Prototype 2"/ ubuntu@140.238.195.121:~/pbt205/

Log in:

    ssh -i ~/Downloads/ssh-key-2026-11-18.key ubuntu@140.238.195.121

Go to the project:

    cd ~/pbt205

Rebuild and restart (takes a minute or two):

    docker compose up -d --build

Check it:

    docker compose ps

Reload https://pbt-trading.tech with Cmd+Shift+R so the browser fetches the new files.

## 4. Save the code to GitHub

Run these on the Mac, in the project folder.

    git add -A

    git commit -m "what you changed"

    git push

## 5. Run the tests

On the Mac, in the project folder, with the environment turned on:

    python3 -m pytest

## 6. Look at what the services are doing

Run these on the server, inside `~/pbt205`.

The website:

    docker compose logs --tail 30 web

Live prices arriving:

    docker compose logs --tail 30 feed

Orders and trades:

    docker compose logs --tail 30 exchange

The https certificate:

    docker compose logs --tail 30 caddy

## 7. When something goes wrong

| What you see | What it means | What to do |
|---|---|---|
| "HTTP ERROR 502" | Caddy is up but the website is still starting | Wait one minute and reload. If it stays, read the web log (section 6) |
| "This site can't be reached" and the page hangs | The server is off, or ports 80 and 443 are closed | Start the instance in the Oracle console, then check the security list has ingress rules for 80 and 443 |
| "can't provide a secure connection" | Caddy has no certificate yet | `docker compose restart caddy`, wait a minute, reload |
| "DNS_PROBE_FINISHED_NXDOMAIN" | The domain is not pointing at the server | Check the A record for pbt-trading.tech is 140.238.195.121 |
| "cannot connect to RabbitMQ" in a log | The service started before RabbitMQ was ready | Nothing. It retries and connects within a few seconds |
| `ssh` says "Connection timed out" | The Oracle instance is stopped | Oracle console, pbt-205, Start |
| A service keeps restarting | It crashes on start | `docker compose logs --tail 50 NAME` with the service name, and read the last lines |

Restart one service:

    docker compose restart web

Restart everything:

    docker compose restart

## 8. Settings

The server keeps its settings in `~/pbt205/.env`. It holds three values:

- `SITE_ADDRESS`, the domain name
- `PBT205_INVITE_CODE`, the code a new user needs to register
- `PBT205_ADMINS`, the usernames who are admins, separated by commas (for example `nahim,akkhan`). If it is empty, the first account ever registered is the admin

An admin also gets an Admin page in the menu. It lists every account, who is online, what people are doing and the chat rooms. From there an admin approves or blocks new accounts, switches approval on or off, and deletes rooms. On the online site new accounts wait for approval until that is switched off.

Only an admin can create chat rooms, delete records, start or stop the simulations, start a trading round and edit the Team page. Everyone else can still trade, chat and view every page.

The file is not in git and is never copied from the Mac. To change the invite code on the server:

    sed -i 's/^PBT205_INVITE_CODE=.*/PBT205_INVITE_CODE=NEW-CODE-HERE/' .env

    docker compose up -d web

The key file `ssh-key-2026-11-18.key` is the only way into the server. Keep it out of the project folder and do not share it.
