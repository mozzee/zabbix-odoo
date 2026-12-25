# Odoo monitoring for Zabbix 7.4

One Odoo add-on and one Zabbix template. Zabbix reads the metrics from Odoo itself, over HTTP or HTTPS.

- No Zabbix agent, no database login, no log file access, nothing to install on the server besides the add-on.
- The same add-on folder works on Odoo 17, 18, 19 and 20.
- Operating system and PostgreSQL metrics are left to their own templates.

| File | Use |
|---|---|
| `zabbix_monitor/` | Odoo add-on |
| `template_odoo_http_7.4.yaml` | Zabbix template |

## Install

### 1. Odoo

1. Copy the `zabbix_monitor` folder into a folder listed in `addons_path`, and make sure the Odoo user can read it.
2. Restart Odoo.
3. Turn on developer mode, then **Apps > Update Apps List**, remove the "Apps" filter, search for **Zabbix Monitor** and install it.
4. Get the access token: see the next section.

From the command line, step 3 is:

```bash
odoo-bin -c /etc/odoo/odoo.conf -d DATABASE -i zabbix_monitor --stop-after-init
```

### 2. Access token

Zabbix sends this token with every request. Odoo refuses requests without it.

**Get the token.** Odoo generates a random token when the add-on is installed, so you only copy it:

1. Sign in to Odoo as a user with the **Administration: Settings** right.
2. Open **Settings** and select **Zabbix Monitor** in the left menu.
3. Click the copy icon next to **Access token**.
4. In Zabbix, paste it into the `{$ODOO.TOKEN}` macro of the host (step 4).

**Generate a new token** if the old one was shared or lost. Use one of these:

- On screen: run `openssl rand -base64 32` on any Linux machine, paste the result into **Access token** and click **Save**.
- From the command line, as the user that runs Odoo. This saves a new token and prints it:

  ```bash
  echo "from odoo.addons.zabbix_monitor import new_token; print('TOKEN:', new_token(env))" \
    | odoo-bin shell -c /etc/odoo/odoo.conf -d DATABASE --no-http
  ```

The new token works at once, without a restart, and the old one stops working. Update `{$ODOO.TOKEN}` in Zabbix right after.

**Turn access off:** clear the field and click **Save**. Every request is then refused.

With several databases, each database has its own token.

### 3. Test

```bash
curl -k -H "X-Zabbix-Token: TOKEN" http://ODOO_ADDRESS:8069/zabbix_monitor/metrics
```

The answer is a JSON document. Use `https://` in the same way.

### 4. Zabbix

1. **Data collection > Templates > Import**: `template_odoo_http_7.4.yaml`.
2. Create a host for the Odoo system, or use an existing one, and link **Odoo by HTTP**. No interface is needed.
3. Set the host macros:

| Macro | Value |
|---|---|
| `{$ODOO.URL}` | `http://10.0.0.5:8069` or `https://erp.example.com`. No slash at the end |
| `{$ODOO.TOKEN}` | The access token from step 2 |

The Zabbix server must be able to reach that address.

## HTTP or HTTPS

Both work, and so does an HTTP address that redirects to HTTPS. Self-signed certificates are accepted, because Zabbix does not verify certificates unless you turn on **SSL verify peer** in the items.

With plain HTTP the token travels unencrypted. Use it inside a private network or VPN, and HTTPS everywhere else. The token only gives access to these metrics.

## Several databases on one address

If `dbfilter` already selects one database per host name, nothing else is needed. Otherwise:

1. Set `{$ODOO.DB}` to the database name and `{$ODOO.LOGIN.PATH}` to `/web/login?db=NAME`.
2. On Odoo 17 and 18 only, add the add-on to `odoo.conf` and restart: `server_wide_modules = base,web,zabbix_monitor`

Create one Zabbix host per database. Each database has its own token.

## What it watches

| Area | Metrics | Alerts |
|---|---|---|
| Availability | Health address, login page, websocket, uptime | Web down, login page broken or slow, websocket down, restart |
| Performance | Response time (average, median, p95), slowest and longest running request, share spent in SQL, workers busy, requests waiting | High p95, long request, workers almost full, requests waiting |
| Errors | Server errors, log errors, requests cut off, full connection pool | Each of these, with the cause or the address of the request where available |
| Scheduled jobs | Delay, failures, each job on or off | Jobs late, job failing, job switched off |
| Modules | Waiting for install or upgrade | Stuck for 30 minutes (Odoo runs no scheduled jobs in this state) |
| Email | Waiting, oldest, failed | Queue stuck, emails failing |
| Users and security | Online, logged in today, internal accounts, failed logins, database manager | Many failed logins, database manager open |
| Optional | OCA `queue_job`, Enterprise expiration date | Created only where they exist |

The template includes a dashboard with three pages. Every limit is a macro on the template, with a description.

## Problems

| Symptom | Fix |
|---|---|
| 403 | Token missing, wrong or replaced: copy it again (step 2). With several databases, `{$ODOO.DB}` is missing or wrong |
| 404 | The add-on is not installed in that database, Odoo was not restarted, or several databases share the address (see above) |
| 403 still shown on one item, but others have values | Old message from before the token was set. Template 7.4-3 or later clears it |
| "Web interface is down" with a status in the alert | Open `{$ODOO.URL}/web/health` from the Zabbix server: `curl -k -i ADDRESS/web/health` must return 200 |
| Timeout | All workers are busy, or a firewall blocks the Zabbix server |
| Websocket alert, but Odoo works | Send `/websocket` to `gevent_port` in the reverse proxy, or set `{$ODOO.WEBSOCKET.CHECK}` to 0 |
| "Database manager is open" | Set `list_db = False` in `odoo.conf`, or block `/web/database` in the reverse proxy |
| HTTP worker count is approximate | Install the Python package `setproctitle` |

## Good to know

- Odoo Online (odoo.com hosting) does not allow custom add-ons, so only the web checks work there.
- With several Odoo servers behind a load balancer, each answer covers the server that replied. Point one Zabbix host at each server.
- "Requests waiting" needs Linux. Behind Docker it works, because Odoo reads it inside the container.
- Failed logins and retried transactions need the default log level `info`.
- To turn monitoring off, clear the token or uninstall the add-on.
- Counters are kept in `<data_dir>/zabbix_monitor/`, not in the database.
