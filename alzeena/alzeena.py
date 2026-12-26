#!/usr/bin/env python3
"""Asterisk AGI + durable HTTPS event delivery + loopback AMI status observer.
Standard library only. Never prints credentials or HTTP bodies to logs.
"""
import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import signal
import socket
import sys
import time
import urllib.request
import uuid

CONFIG = os.environ.get('ALZEENA_BRIDGE_CONFIG', '/etc/asterisk/alzeena/bridge.json')


def post(config, endpoint, payload):
    if not config['api_url'].startswith('https://'):
        raise ValueError('HTTPS is required')
    body = json.dumps(payload, separators=(',', ':')).encode()
    stamp = str(int(time.time()))
    signature = hmac.new(config['token'].encode(), stamp.encode()+b'.'+body, hashlib.sha256).hexdigest()
    request = urllib.request.Request(config['api_url'].rstrip('/')+'/'+endpoint, data=body,
        headers={'Content-Type': 'application/json', 'Accept': 'application/json', 'User-Agent': 'Alzeena-PBX-Bridge/1.0',
                 'X-PBX-Timestamp': stamp, 'X-PBX-Signature': signature})
    # No redirect forwarding of authentication headers to a different host.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    with urllib.request.build_opener(NoRedirect).open(request, timeout=5) as response:
        return json.load(response)


def spool(config, event):
    root = Path(config['spool'])
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = root / (event['event_id']+'.json')
    temporary = root / (event['event_id']+'.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as out:
        json.dump(event, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temporary, target)


class AGI:
    def __init__(self):
        self.environment = {}
        for line in sys.stdin:
            if not line.strip():
                break
            key, _, value = line.strip().partition(': ')
            self.environment[key] = value

    def command(self, value):
        print(value, flush=True)
        return sys.stdin.readline().strip()

    def get(self, key):
        result = self.command('GET VARIABLE '+key)
        match = re.match(r'200 result=1 \((.*)\)$', result)
        return match.group(1) if match else ''

    def set(self, key, value):
        value = str(value)
        if any(c in value for c in '\r\n"\\'):
            raise ValueError('Unsafe channel value')
        self.command(f'SET VARIABLE {key} "{value}"')


def agi(config, mode):
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    channel = AGI()
    if mode in ('start', 'answer', 'end'):
        linked = channel.get('CC_LINKED')
        if not re.fullmatch(r'[a-zA-Z0-9_.-]{1,100}', linked):
            raise ValueError('Invalid linked ID')
        event = {'event_id': str(uuid.uuid4()), 'linked_id': linked,
            'leg_id': channel.environment.get('agi_uniqueid'), 'type': mode,
            'occurred_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'direction': channel.get('CC_DIRECTION'), 'caller': channel.get('CC_CALLER') or 'anonymous',
            'destination': channel.get('CC_DEST'), 'extension': channel.get('CC_AGENT') or None}
        if mode == 'end':
            event['reason'] = channel.get('CC_REASON') or channel.get('DIALSTATUS') or 'NOANSWER'
            recording = channel.get('CC_RECORDING')
            if recording:
                event['recording'] = recording
        spool(config, event)
        return
    channel.set('CC_ALLOWED', 0)
    if mode == 'authorize':
        number = channel.get('CC_DEST')
        result = post(config, 'authorize', {'extension': channel.get('CC_AGENT'), 'number': number, 'permit': channel.get('CC_PERMIT')})
        if not result.get('allowed'):
            return
        if not re.fullmatch(r'8801[3-9][0-9]{8}', number):
            raise ValueError('Disallowed destination')
        if config['dial_prefix'] not in ('880', '0'):
            raise ValueError('Unsupported provider number format')
        channel.set('CC_DIAL', number if config['dial_prefix'] == '880' else number[2:])
    elif mode in ('route', 'member'):
        result = post(config, 'route', {'did': channel.get('CC_DID')})
        extensions = result['extensions']
        if not extensions or not all(re.fullmatch(r'[0-9]{2,12}', e) for e in extensions):
            return
        if mode == 'member':
            if channel.get('CC_AGENT') not in extensions:
                return
        else:
            if result['mode'] in ('direct', 'available'):
                extensions = extensions[:1]
            channel.set('CC_TARGETS', '&'.join(f'Local/{e}@az-member/n' for e in extensions))
            channel.set('CC_MODE', result['mode'])
            if not re.fullmatch(r'az-[0-9]+', result['queue']):
                raise ValueError('Invalid queue')
            channel.set('CC_QUEUE', result['queue'])
    else:
        raise ValueError('Unknown operation')
    channel.set('__CC_TIMEOUT', min(300, max(5, int(result.get('timeout', 30)))))
    channel.set('__CC_RECORD', int(bool(result['record'])))
    channel.set('CC_LIMIT', min(100, max(1, int(result['channel_limit']))))
    channel.set('CC_ALLOWED', 1)


def ami_status(config):
    # AMI stays on loopback. Never accept a remote management host.
    if config['ami_host'] not in ('127.0.0.1', '::1'):
        raise ValueError('AMI must be loopback')
    with socket.create_connection((config['ami_host'], int(config['ami_port'])), timeout=5) as conn:
        stream = conn.makefile('rwb')
        stream.readline()  # greeting

        def send(fields):
            for value in fields.values():
                if '\r' in str(value) or '\n' in str(value):
                    raise ValueError('Invalid AMI field')
            stream.write(('\r\n'.join(k+': '+str(v) for k, v in fields.items())+'\r\n\r\n').encode())
            stream.flush()

        def read():
            fields = {}
            while True:
                line = stream.readline()
                if not line:
                    raise ConnectionError('AMI closed')
                line = line.decode().strip()
                if not line:
                    if fields:
                        return fields
                    continue
                key, _, value = line.partition(': ')
                fields[key] = value

        send({'Action': 'Login', 'Username': config['ami_username'], 'Secret': config['ami_secret'], 'Events': 'off'})
        if read().get('Response') != 'Success':
            raise ConnectionError('AMI login rejected')

        def listing(action, end):
            identity = str(uuid.uuid4())
            send({'Action': action, 'ActionID': identity})
            events = []
            deadline = time.monotonic()+10
            while time.monotonic() < deadline:
                event = read()
                if event.get('ActionID') != identity:
                    continue
                if event.get('Response') == 'Error':
                    # Asterisk reports an empty contact collection as an error.
                    # Only this exact action/message pair represents a valid empty list.
                    if action == 'PJSIPShowContacts' and event.get('Message') == 'No Contacts found':
                        return []
                    raise ConnectionError('AMI status action rejected')
                if event.get('Event') == end:
                    return events
                if 'Event' in event:
                    events.append(event)
            raise TimeoutError('Incomplete AMI snapshot')

        registrations = listing('PJSIPShowRegistrationsOutbound', 'OutboundRegistrationDetailComplete')
        contacts = listing('PJSIPShowContacts', 'ContactListComplete')
        mapping = json.loads(Path(config['agent_map']).read_text())
        states = {extension: 'unregistered' for extension in mapping.values()}
        for contact in contacts:
            endpoint = contact.get('Endpoint')
            if endpoint in mapping and contact.get('Status') in ('Reachable', 'Avail', 'Available'):
                states[mapping[endpoint]] = 'registered'
        trunk = next((r for r in registrations if r.get('ObjectName') == config.get('registration', 'az-registration')), {})
        registration = 'registered' if trunk.get('Status') == 'Registered' else ('unregistered' if trunk else 'unknown')
        return {'observed_at': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'registration': registration,
                'agents': [{'extension': e, 'status': s} for e, s in states.items()]}


def worker(config):
    next_status = 0
    while True:
        for path in sorted(Path(config['spool']).glob('*.json')):
            try:
                post(config, 'events', json.loads(path.read_text()))
                path.unlink()  # only after successful durable application ingestion
            except Exception as error:
                print('Event delivery retained for retry: '+type(error).__name__, file=sys.stderr)
        if time.monotonic() >= next_status:
            try:
                post(config, 'status', ami_status(config))
            except Exception as error:
                print('PBX observation failed: '+type(error).__name__, file=sys.stderr)
            next_status = time.monotonic()+30
        time.sleep(2)


if __name__ == '__main__':
    try:
        with open(CONFIG) as source:
            settings = json.load(source)
        if sys.argv[1] == 'worker':
            worker(settings)
        else:
            agi(settings, sys.argv[1])
    except Exception as error:
        print('Alzeena bridge failed: '+type(error).__name__, file=sys.stderr)
        sys.exit(1)
