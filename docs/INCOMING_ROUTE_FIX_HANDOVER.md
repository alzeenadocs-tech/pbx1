# Handover Note — Problem 1: Incoming call e phone e ring aschilo na (Missed dekhacchilo)

## Ki hoisilo (symptom)

- Provider `09652000622` number e incoming call pathay.
- Kintu dashboard e call ta **Missed / Unassigned** dekhacchilo, ar agent er phone/dialpad e **ring aschilo na** — caller busy tone peto.
- Mane call ta backend porjonto pouchacchilo (tai dashboard e entry), kintu kono agent ke ring korar jonno pathano hoyni.

## Asol karon (root cause)

Backend er `route()` method ta exact string match kore:

```php
// app/Http/Controllers/Telephony/PbxController.php -> route()
$route = DB::table('sip_routes')->where('did', $d['did'])->where('enabled', true)->first();
abort_unless($route, 404);
```

`sip_routes` table e 2 ta somossa chilo:

| id | did | mode | enabled (age) | somossa |
|----|-----|------|---------------|---------|
| 1 | `09652000622` | queue | **0 (bondho)** | Provider je DID pathay (`09652000622`), sei row tai bondho chilo |
| 2 | `+8809652000622` | ring_group | 1 (chalu) | Format mismatch — `+880` soho, kintu provider `+880` chara pathay |

Tai query te kono row match kore na -> backend **404** dey -> Asterisk AGI route fail kore -> call queue te dhukar agei busy hoye jay.

## Fix — kono code change lage nai, data fix

Eta **code bug na, database row er vul**. Fix chilo sudhu row ta enable kora.

Backend server e (live path: `/home/alzeena-backend/htdocs/sell.alzeena.online`):

```bash
cd /home/alzeena-backend/htdocs/sell.alzeena.online
php artisan tinker
```

Tinker er vitore age check korun:

```php
DB::table('sip_routes')->get(['id','did','mode','enabled']);
```

Tarpor `09652000622` row ta enable korun:

```php
DB::table('sip_routes')->where('did', '09652000622')->update(['enabled' => true]);
```

Duplicate `+880...` row ta confusion er jonno bondho kore din (optional, recommended):

```php
DB::table('sip_routes')->where('did', '+8809652000622')->update(['enabled' => false]);
```

> UI diyeo kora jay: CRM dashboard er Routes settings theke `09652000622` route er **Enabled** toggle on kore din.

## Verification

1. Mobile theke `09652000622` e call din.
2. PBX server e dek hun: `tail -f /var/log/asterisk/queue_log` — `ENTERQUEUE` er por agent ring (`RINGNOANSWER`/`CONNECT`) dekhabe, sathe sathe `ABANDON` hobe na.
3. Agent er browser phone e ring asbe; answer korle dashboard e **Completed** entry asbe.

## Optional permanent code fix (future-proof, ekhon kora hoyni)

Jodi chan provider `+880...` format e pathaleo match hobe, tahole `PbxController::route()` te query er age DID normalize korte hobe, e.g. leading `+` soriye `880` prefix ke `0` te convert kora:

```php
$did = ltrim($d['did'], '+');
if (str_starts_with($did, '880')) {
    $did = '0' . substr($did, 3);
}
$route = DB::table('sip_routes')->where('did', $did)->where('enabled', true)->first();
```

Ei code fix ta kora hoyni — ekhono exact match e chole, tai **row er `did` format provider er pathano format er sathe miliye rakhte hobe** (`09652000622`, `+880` chara).

## Note

- Table schema: `database/migrations/2026_12_19_000001_create_telephony_tables.php` -> `sip_routes` (`did` string unique, `enabled` boolean default true).
- Eta **Problem 1** er note. Er pore arekta alada somossa hoisilo (purano server e Asterisk chalu thakay provider ek call 2 server e pathaichilo) — setar sathe etar somporko nai.
