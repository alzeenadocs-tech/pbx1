# Backend Patch — Queue ring-all (eksathe sob agent ring)

Live PBX e `strategy=ringall` apply kora hoye geche, kintu `telephony:export` abar chalale backend generated file overwrite kore `rrmemory` kore dibe। Permanent korte backend repo te ei ek line change lagbe।

## Repo o file

- Repo: `alzeenadocs-tech/alzeena`
- File: `app/Console/Commands/ExportTelephony.php`
- Function: `queues()` (line ~169)

## Change

Age:

```php
$text .= "\n[az-{$route->id}]\nstrategy=rrmemory\ntimeout=15\nretry=2\nringinuse=no\njoinempty=no\nleavewhenempty=yes\nmaxlen=20\n";
```

Pore:

```php
$text .= "\n[az-{$route->id}]\nstrategy=ringall\ntimeout=30\nretry=2\nringinuse=no\njoinempty=no\nleavewhenempty=yes\nmaxlen=20\n";
```

## Deploy er por

1. Backend server e code update (git pull / deploy)
2. `php artisan telephony:export`
3. Generated `queues.conf` PBX e deploy kore `queue reload all`

## Verification

PBX e: `grep strategy /etc/asterisk/alzeena/queues.conf` -> `strategy=ringall` dekhabe। Phone theke test call dile connected sob agent er screen eksathe ring korbe।

## Note

Backend patch merge na howa porjonto keu `telephony:export` kore PBX e deploy korben na — korle ring-all abar `rrmemory` hoye jabe, tokhon live e abar sed diye thik korte hobe।
