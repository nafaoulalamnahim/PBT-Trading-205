# Running the project on a server (Oracle Cloud Always Free)

The server runs six containers: RabbitMQ, the exchange, the live price feed,
the contact tracker, the website and Caddy (which adds https).

## 1. What we used

- An Oracle Cloud account with **Sydney** as the home region.
- One Always Free instance: Ubuntu 24.04, shape `VM.Standard.E2.1.Micro`, 1 OCPU, 1 GB,
  with 2 GB of swap added. (`VM.Standard.A1.Flex` was out of capacity in Sydney.)
- Ports 80 and 443 opened in the instance's security list (ingress, source 0.0.0.0/0).
- The domain `pbt-trading.tech` with an A record pointing at the server's public IP.
  Https needs a name; a bare IP address will not work.

## 2. Set up the server (once)

Connect from the Mac (use the key file downloaded when creating the instance):

    ssh -i ~/Downloads/oracle.key ubuntu@SERVER_IP

Install Docker:

    curl -fsSL https://get.docker.com | sudo sh
    sudo usermod -aG docker ubuntu
    exit

## 3. Copy the project to the server

Run on the Mac, inside the project folder:

    rsync -av -e "ssh -i ~/Downloads/oracle.key" \
      --exclude .venv --exclude .git --exclude data --exclude logs \
      --exclude node_modules --exclude __pycache__ \
      ./ ubuntu@SERVER_IP:~/pbt205/

Run the same command again whenever the code changes.

## 4. Start everything

On the server:

    cd ~/pbt205
    cp env.example .env
    nano .env                      # set SITE_ADDRESS
    docker compose up -d --build

The first start takes a few minutes. Then open `https://SITE_ADDRESS`.

The invite code new users need:

    docker compose logs web | grep -i invite

## 5. Everyday commands

    docker compose ps                  # is everything running
    docker compose logs -f feed        # watch the live prices arrive
    docker compose logs -f exchange    # watch orders and trades
    docker compose up -d --build       # after copying new code
    docker compose down                # stop (data is kept)

## 6. If the site does not open

- `docker compose ps`: every service should say "running" or "healthy".
- `docker compose logs caddy`: certificate problems show here. The name must
  already point at the server before Caddy starts.
- Ports: check the security list in the Oracle console. If they are open there
  and it still fails, open them on the server too:

      sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
      sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
      sudo netfilter-persistent save

## Notes

- RabbitMQ is not reachable from the internet; only ports 80 and 443 are published.
- Accounts, trades and chat history live in the `appdata` volume and survive restarts.
- Waiting orders are forgotten when the exchange restarts (see the report's limitations).
