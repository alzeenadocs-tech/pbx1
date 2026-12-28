# Step-by-step guide — VPS থেকে প্রথম কল পর্যন্ত

Domain: **demo.shakiljony.com** · Backend (CRM): sells.alzeena.online (আগের মতোই থাকলে)
এই guide অনুসরণ করলে একটা নতুন Ubuntu VPS-এ Asterisk PBX + bridge + admin panel
setup হয়ে যাবে, আর শেষে outgoing/incoming দুই দিকের test call করা যাবে।

> English technical reference: `VPS_SETUP.md` (এই একই ফোল্ডারে)।

---

## 0. শুরু করার আগে যা লাগবে (checklist)

- [ ] **VPS:** Ubuntu 24.04 LTS, অন্তত **2 vCPU / 4 GB RAM / 40 GB SSD**
      (স্বস্তির জন্য 4 vCPU / 8 GB / 80 GB)। Static public IP থাকতে হবে।
- [ ] **Domain:** `demo.shakiljony.com` — কোনো registrar/Cloudflare-এ DNS edit করার access।
- [ ] **Provider (KS Network) তথ্য:** trunk username/password, port, transport,
      channel limit, dial format (`880` prefix)। Backend dashboard-এর
      *Call Center → Settings*-এ আগের মান থাকলে সেখান থেকেই নিন।
- [ ] **Backend access:** sells.alzeena.online-এর admin login, যেখানে
      *Call Center*-এর permission আছে। Backend যদি নতুন VPS-এই বসান,
      Appendix A দেখুন।
- [ ] এই repo-র একটা clone VPS-এ নিতে হবে (Step 4)।

সময় লাগবে: DNS propagation বাদে মোটামুটি ৩০–৬০ মিনিট।

---

## 1. VPS তৈরি করুন

1. VPS provider থেকে Ubuntu 24.04 image দিয়ে server নিন; public IP টা লিখে রাখুন (ধরুন `<VPS_IP>`)।
2. Provider panel থেকে root password / SSH key হাতে রাখুন।

## 2. DNS সেট করুন

`demo.shakiljony.com`-এর জন্য **A record** যোগ করুন:

| Type | Name | Value | TTL |
|---|---|---|---|
| A | `demo` | `<VPS_IP>` | 300 |

Propagation যাচাই (আপনার PC/Mac থেকে):

```bash
dig +short demo.shakiljony.com        # অথবা: nslookup demo.shakiljony.com
# উত্তর: <VPS_IP> আসতে হবে। না এলে 5–15 মিনিট অপেক্ষা করুন।
```

⚠️ Cloudflare ব্যবহার করলে এই record-এ **Proxy (orange cloud) বন্ধ রাখুন**
(DNS only) — SIP/WSS সরাসরি VPS-এ যাবে, Cloudflare proxy দিয়ে WebSocket 8089-port
সাধারণত কাজ করে না।

## 3. VPS-এ SSH login করুন

```bash
ssh root@<VPS_IP>
apt update && apt upgrade -y        # প্রথমবারের জন্য ভালো
timedatectl                         # সময়/timezone ঠিক আছে কিনা (ঢাকা হলে Asia/Dhaka)
```

> Clock ভুল হলে PBX↔backend HMAC (±300s) fail করবে — NTP sync চালু রাখুন:
> `timedatectl set-ntp true`

## 4. এই repo VPS-এ clone করুন

```bash
cd /root
git clone -b arena/ce391ebe-pbx1 https://github.com/alzeenadocs-tech/pbx1.git
cd pbx1
ls            # setup-vps.sh, alzeena/, admin-panel/, asterisk-backup-20261222-081404/ দেখতে পাবেন
```

Repo private হলে clone-এর সময় token/deploy-key লাগবে — provider panel থেকে
SSH key যোগ করাই সহজতম। `-b arena/ce391ebe-pbx1` দিচ্ছি কারণ latest domain
commit টা এই branch-এ; `main`-এর snapshot-ও চলবে (script `--domain` দিয়ে
hostname বসিয়ে দেয়), তবু latest টাই নিন।

## 5. One-shot setup চালান

```bash
sudo bash setup-vps.sh --domain demo.shakiljony.com --provider-ip <KS_PROVIDER_IP>
```

- `--provider-ip` জানা না থাকলে বাদ দিন — script সতর্কতা দেবে, পরে panel/ufw
  দিয়ে 5060 port provider IP-তে সীমাবদ্ধ করুন।
- Script যা যা করবে (8 ধাপ): package install → certbot cert →
  পুরনো config backup নিয়ে snapshot বসানো (external IP ও cert path এই
  server অনুযায়ী) → recording notice তৈরি → bundle+bridge install →
  admin panel + nginx TLS → UFW firewall → service চালু করে verify।
- শেষে `/root/alzeena-setup-summary.txt` তৈরি হবে — পড়ুন।

সম্ভাব্য সময়: ৫–১৫ মিনিট (package download-এর ওপর নির্ভর করে)।

## 6. যাচাই করুন সব ঠিকমতো উঠেছে

Script শেষে registration output দেখাবে; আবার দেখতে:

```bash
asterisk -rx "pjsip show registrations"
# az-registration (বা ks-registration) = Registered থাকতে হবে
asterisk -rx "pjsip show endpoints" | head
asterisk -rx "queue show az-1"
systemctl is-active asterisk alzeena-bridge
cat /root/alzeena-setup-summary.txt
```

Trunk `Registered` না হলে আগে Step 8 (backend export/deploy) শেষ করুন —
trunk credential backend DB থেকেই export হয়ে আসে।

## 7. Admin panel-এ login করুন

```bash
cat /root/alzeena-pbx-admin-password.txt    # প্রাথমিক password (0600 file)
```

Browser-এ: **https://demo.shakiljony.com:8443/**

1. ওই password দিয়ে login করুন → সঙ্গে সঙ্গে **Settings → Change admin password** দিয়ে নিজের password বসান।
2. Dashboard cards দেখুন: Services / Trunk registration / Queued events /
   Recording notice / Certificate — সবুজ মানেই ঠিক।
3. কোনো card লাল হলে card-এর উপর ক্লিক নয় — **PBX operations** পেজে
   সংশ্লিষ্ট log দেখুন (Bridge log / Asterisk log বাটন)।

## 8. Backend (Laravel)-এ telephony সেট করুন

Backend server-এ (আগের sells server-এই হলে সেখানে):

**.env-এ এই মানগুলো বসান** (`php artisan config:cache` এরপর):

```bash
TELEPHONY_ENABLED=true
TELEPHONY_WSS_URL=wss://demo.shakiljony.com:8089/ws
TELEPHONY_DOMAIN=demo.shakiljony.com
TELEPHONY_PBX_TOKEN=<bridge.json-এর token-এর সাথে হুবহু একই>
TELEPHONY_RECORDING_ROOT=/var/spool/asterisk/monitor/alzeena   # একই VPS হলে
TELEPHONY_ICE_SERVERS=["stun:stun.l.google.com:19302"]
```

> Token মেলানো সবচেয়ে বেশি ভুল হয়: PBX-এ `cat /etc/asterisk/alzeena/bridge.json`-এর
> `token` আর Laravel `.env`-এর `TELEPHONY_PBX_TOKEN` **হুবহু এক** হতে হবে।
> ভবিষ্যতে export চালালে export-ই এই token bridge.json-এ বসিয়ে দেবে।

**Dashboard-এ (Call Center →):**

1. **Settings:** provider domain/username/password/port/transport/codecs,
   `dial_prefix=880`, `channel_limit` (provider-এর মোট অনুমোদিত channel),
   recording চালু করলে consent checkbox-এ সাইন।
2. **Agents:** প্রতিটি staff user-এর জন্য extension (যেমন 2001), SIP username
   (`az2001` ফরম্যাটে), `can_call` / `can_receive` চালু করুন।
3. **Incoming routes:** DID `09652000622` → mode (`queue` হলে কোন agent গুলো,
   `direct` হলে একজন), timeout, দরকার হলে business hours।

## 9. Export করে PBX-এ deploy করুন

Backend server-এ:

```bash
php artisan telephony:export
scp -r storage/app/private/telephony-staging/alzeena root@<VPS_IP>:/root/alzeena-export
```

PBX admin panel → **PBX operations → Deploy bundle** → path `/root/alzeena-export`
→ Deploy। Output-এ `registrations` যাচাই দেখাবে; trunk `Registered` হতে হবে।

তারপর: `usermod -aG asterisk www-data`-এর বদলে panel-এর user-ই যথেষ্ট;
তবে Laravel যদি একই VPS-এ থাকে, recording পড়তে
`usermod -aG asterisk www-data` (অথবা `setfacl`) দিন।

> Panel-এর **Provision** পেজ দিয়েও একই কাজ DB থেকে সরাসরি করা যায়
> (একই VPS-এ DB থাকলে)। Export-deploy আর Provision — **একটা পথই** ব্যবহার করুন।

## 10. Recording notice যাচাই করুন

Script espeak দিয়ে notice বানালে শুনে দেখুন — wording পছন্দ না হলে নিজের
রেকর্ডিং বসান:

```bash
ffmpeg -i your-notice.mp3 -ar 8000 -ac 1 -acodec pcm_s16le \
  /var/lib/asterisk/sounds/custom/alzeena-recording-notice.wav
asterisk -rx "core show file custom/alzeena-recording-notice"
```

⚠️ Notice না থাকলে recording-ওয়ালা কল connect-ই হবে না (fail-closed design)।

## 11. প্রথম test call গুলো করুন (এই ক্রমে)

1. **Outgoing:** এজেন্ট CRM dialer থেকে নিজের মোবাইলে কল → দুই দিকে কথা হয়?
   recording চালু থাকলে answer-এর পর notice শোনা যায়? Hangup-এর পর CRM
   history-তে answered log + talk time এসেছে?
2. **Incoming:** মোবাইল থেকে DID-তে কল → এজেন্টের ব্রাউজারে ring → answer →
   hold/mute/keypad/দুই দিক থেকে hangup পরীক্ষা করুন; history-তে log?
3. **Busy/away:** এজেন্ট away থাকলে ring হয় না তো? কল চলাকালীন দ্বিতীয় কল?
4. **No agent / closed hours:** route-এর business hours বাইরে কল করলে busy tone-ই স্বাভাবিক।
5. **Recording playback:** history থেকে play হয়? (একই VPS-এ হলে সরাসরি;
   না হলে recording sync লাগবে — Appendix B।)

সব ঠিক থাকলে: **TELEPHONY_ENABLED=true** করে provider enable করুন — system live।

## 12. দৈনন্দিন কাজ (সব panel থেকে)

| কাজ | কোথায় |
|---|---|
| Reload (config বদলের পর) | Panel → PBX operations → Reload all |
| Agent/route বদলের পর PBX-এ পাঠানো | Backend export → Panel → Deploy bundle (অথবা Provision) |
| Bridge আটকে গেলে | Panel → Restart bridge → Bridge log দেখুন |
| Backup এখনই নেওয়া | Panel → Backup now (`/root/asterisk-backup-*`) |
| Restore | Panel → Restore (আগের backup বেছে; আগে safety backup হয়) |
| Trunk/agent online দেখা | Panel → Dashboard + Live status; CRM dashboard-ও একই status দেখায় |

## 13. Backup ও রক্ষণাবেক্ষণ

- **Cron backup** (offsite): `/etc/asterisk` + DB dump + recording ফোল্ডার।
- **Recording prune:** backend-এ daily cron:
  `0 2 * * * php artisan telephony:prune --apply`
- **Cert renew:** certbot timer নিজে renew করে; renew-এর পর Asterisk-এর
  TLS reload দরকার হতে পারে — panel-এ cert days card লাল হলেই সতর্ক হোন।
- **OS update:** security update ঠিক আছে; Asterisk major version upgrade
  করার আগে full backup + `pjsip show endpoints` যাচাই।

---

## Troubleshooting

| লক্ষণ | কী দেখবেন |
|---|---|
| CRM-এ PBX "unknown" | Bridge log (panel), token match (Step 8), server clock sync, PBX থেকে backend URL-এ পৌঁছায় কিনা: `curl -I https://sells.alzeena.online` |
| Trunk registration rejected | Provider credential (Settings), export আবার deploy, `pjsip show registrations` output-এ error code |
| Outgoing কল হয় না (21/rejected) | Agent-এর `can_call` + lease alive (CRM-এ connected?), permit 30s-এর মধ্যে SIP INVITE গেছে কিনা (dialer-ই পাঠায়), number format (`8801[3-9]…`) |
| Incoming ring হয় না | Route-এ DID হুবহু মেলে? Route enabled? Agent available + CRM tab খোলা (lease)? Panel → Live → registrations-এ agent আছে? |
| একদিকে/দুইদিকে audio নেই | Firewall-এ RTP range 10000–20000/udp খোলা? `pjsip.conf` external IP এই VPS-এর? Browser-এ TURN লাগতে পারে (`TELEPHONY_ICE_SERVERS`) |
| Recording play হয় না (404) | File কি PBX spool-এ আছে? Laravel user-এর read permission (asterisk group), `TELEPHONY_RECORDING_ROOT` path |
| Panel login হয় না | Password file: `/root/alzeena-pbx-admin-password.txt`; বারবার ভুল দিলে 10 মিনিট lock — `rm /var/lib/alzeena-pbx-admin/login-attempts.json` (root) |
| Cert expired সতর্কতা | `certbot renew` চালান, panel cert-days দেখুন, প্রয়োজনে Asterisk restart |

## নিরাপত্তা checklist

- [ ] Panel password বদলানো হয়েছে (Step 7)
- [ ] SSH: password login বন্ধ করে key চালু (fail2ban script চালু করেছে)
- [ ] SIP 5060 provider IP দিয়ে সীমাবদ্ধ (`--provider-ip`)
- [ ] AMI 5038 public নয়: `ss -tlnp | grep 5038` → 127.0.0.1 দেখতে হবে
- [ ] Snapshot-এর পুরনো secret গুলো (trunk password, bridge token, agent
      password) rotate করা — নতুন export-ই agent/AMI secret নতুন করে দেয়;
      trunk password backend Settings থেকে বদলান

---

## Appendix A — Laravel backend-ও একই VPS-এ বসালে (ঐচ্ছিক)

```bash
sudo bash setup-vps.sh --domain demo.shakiljony.com --with-backend-deps
# এরপর:
git clone <backend-repo> /var/www/alzeena && cd /var/www/alzeena
composer install --no-dev --optimize-autoloader
npm ci && npm run build
# MariaDB-তে database + user বানিয়ে .env লিখুন (Step 8-এর মানসহ), তারপর:
php artisan migrate --path=database/migrations/2026_12_19_000001_create_telephony_tables.php
php artisan config:cache
```

Nginx-এ sells domain-এর vhost (PHP-FPM) এই সময়ই যোগ করুন, প্রথম admin
user তৈরি করে **Admin** role-এ telephony permission দিন, তারপর Step 8–11।

## Appendix B — PBX আর backend আলাদা server হলে

- Bridge শুধু public HTTPS API-তে কথা বলে — আলাদা firewall rule লাগে না।
- Recording PBX থেকে backend-এ আনতে হবে: সহজতম, PBX-এ systemd timer দিয়ে
  spool ফোল্ডার rsync করা backend-এর `TELEPHONY_RECORDING_ROOT`-এ (SSH key সহ)।
- Panel deploy তখন SSH দিয়ে PBX-এ bundle পাঠিয়ে Panel → Deploy bundle
  (bundle folder টা PBX VPS-এর `/root/...` পথে থাকতে হবে)।
