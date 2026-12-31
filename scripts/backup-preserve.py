"""Append encrypted content-addressed editorial records/media to a separate bucket.

No delete/sync-delete operation exists. An existing hash-addressed object is reused.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path


def records(root):
    for kind, filename in [('articles', 'articles.json'), ('translations', 'translations.json'),
                           ('revisions', 'revisions.json'), ('storage-metadata', 'objects.json'),
                           ('buckets', 'buckets.json')]:
        for record in json.loads((root / filename).read_text()):
            yield kind, json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    for path in sorted((root / 'storage').rglob('*')):
        if path.is_file():
            yield 'media', path
    yield from external_records(root)


def external_records(root):
    coverage = root / 'external-media.json'
    if coverage.is_file():
        yield 'external-media-metadata', coverage.read_bytes()
        for record in json.loads(coverage.read_text())['records']:
            if record.get('captured'):
                path = (root / record['path']).resolve()
                if not path.is_relative_to((root / 'external-media').resolve()) or not path.is_file():
                    raise ValueError('Missing or unsafe captured external image')
                if sha256(path) != record['sha256']:
                    raise ValueError('External media checksum mismatch')
                yield 'media', path


def sha256(value):
    if isinstance(value, Path):
        with value.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest()
    return hashlib.sha256(value).hexdigest()


def preservation_prefix(recipient):
    # Deduplicate only within a recipient generation; old keys may be unrecoverable.
    return 'editorial/key-' + hashlib.sha256(recipient.encode('ascii')).hexdigest() + '/'


def ordered_unique_records(items, prefix, known):
    """Check each distinct content key once; upload new content before old rechecks."""
    unique = {}
    for kind, value in items:
        key = f'{prefix}{kind}/{sha256(value)}.age'
        unique.setdefault(key, value)
    # A quota error while reverifying old objects must not block new captures first.
    for key in sorted(unique, key=lambda key: key in known):
        yield key, unique[key]


# A free-tier daily run must leave room for the emergency ZIP, other clients,
# and provider-side accounting. This is a nominal per-run request bound, not
# an account-wide usage counter. New data gets an immediate full roundtrip;
# old data rotates across seven UTC days.
AUDIT_DAYS = 7
READ_BUDGET = 1000
BYTE_BUDGET = 500_000_000
RECENT_DAYS = 2


def utc_timestamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)


def audit_slot(key):
    return int(sha256(key.encode('utf-8')), 16) % AUDIT_DAYS


def recent_object(item, now):
    # Recheck recent uploads, including ones a failed previous run might have
    # written but not finished verifying. Missing timestamps are conservative.
    try:
        age = now - utc_timestamp(item['LastModified'])
        return age <= timedelta(days=RECENT_DAYS)
    except (KeyError, ValueError, TypeError, AttributeError):
        return True


def plan_archive(items, prefix, known, now, *, external_only=False,
                 read_budget=READ_BUDGET, byte_budget=BYTE_BUDGET):
    """Plan new writes and one rotating full-byte audit, without remote I/O."""
    unique = dict(ordered_unique_records(items, prefix, known))
    reads = downloaded = 0
    new = []
    due = []
    deferred_new = deferred_due = 0

    def reserve(cost, size):
        nonlocal reads, downloaded
        if size < 0:
            raise ValueError('Invalid archive object size')
        if reads + cost > read_budget or downloaded + size > byte_budget:
            return False
        reads += cost
        downloaded += size
        return True

    for key, value in unique.items():
        if key in known:
            continue
        size = value.stat().st_size if isinstance(value, Path) else len(value)
        # Conservative upper estimate for age's header and authenticated chunks.
        estimate = size + (size // 65536 + 1) * 32 + 65536
        if reserve(2, estimate):
            new.append((key, value))
        else:
            deferred_new += 1

    prior = set(known) & set(unique) if external_only else set(known)
    slot = now.date().toordinal() % AUDIT_DAYS
    recent = {key for key in prior if recent_object(known[key], now)}
    scheduled = {key for key in prior if audit_slot(key) == slot}
    required = recent | scheduled
    # Recent potentially incomplete uploads first, then this UTC day's shard.
    for key in sorted(required, key=lambda key: (key not in recent, key)):
        size = int(known[key]['Size'])
        if reserve(3, size):
            due.append(key)
        else:
            deferred_due += 1
    return {
        'new': new, 'due': due, 'slot': slot,
        'prior': len(prior), 'not_due': len(prior - required),
        'deferred_new': deferred_new, 'deferred_due': deferred_due,
        'planned_reads': reads, 'planned_bytes': downloaded,
    }


def preserve(root, external_only=False):
    bucket = os.environ['B2_ARCHIVE_BUCKET']
    if bucket == os.environ['B2_BUCKET']:
        raise ValueError('Preservation must use a separate bucket without expiry rules')
    base = ['aws', '--endpoint-url', os.environ['B2_ENDPOINT'], '--output', 'json', 's3api']
    prefix = preservation_prefix(os.environ['BACKUP_AGE_RECIPIENT'])
    # Do not allow automatic retries to multiply the nominal read budget.
    os.environ['AWS_MAX_ATTEMPTS'] = '1'
    listing = json.loads(subprocess.check_output(base + ['list-objects-v2', '--bucket', bucket, '--prefix', prefix]))
    known = {item['Key']: item for item in listing.get('Contents', [])}
    now = datetime.now(timezone.utc)
    items = external_records(root) if external_only else records(root)
    plan = plan_archive(items, prefix, known, now, external_only=external_only)
    print('Archive plan: UTC shard=' + str(plan['slot'] + 1) + '/' + str(AUDIT_DAYS)
          + '; new=' + str(len(plan['new'])) + '; due=' + str(len(plan['due']))
          + '; historical=' + str(plan['prior']) + '; not_due=' + str(plan['not_due'])
          + '; deferred_new=' + str(plan['deferred_new']) + '; deferred_due=' + str(plan['deferred_due'])
          + '; planned_Class_B_reads=' + str(plan['planned_reads'])
          + '; planned_download_bytes<=' + str(plan['planned_bytes']), flush=True)
    count = 0
    reused = 0
    downloaded = 0
    def reserve_download(size):
        nonlocal downloaded
        if size < 0 or downloaded + size > BYTE_BUDGET:
            raise RuntimeError('Archive download budget exceeded before GET')
        downloaded += size
    with tempfile.TemporaryDirectory() as directory:
        plain = Path(directory) / 'record'
        encrypted = Path(directory) / 'record.age'
        roundtrip = Path(directory) / 'roundtrip.age'
        for key, value in plan['new'] + [(key, None) for key in plan['due']]:
            if key in known:
                head = json.loads(subprocess.check_output(base + ['head-object', '--bucket', bucket, '--key', key]))
                version = head['VersionId']
                digest = head.get('Metadata', {}).get('sha256', '')
                retention = json.loads(subprocess.check_output(base + ['get-object-retention', '--bucket', bucket,
                    '--key', key, '--version-id', version]))['Retention']
                if retention.get('Mode') != 'COMPLIANCE' or datetime.fromisoformat(retention['RetainUntilDate'].replace('Z', '+00:00')) <= datetime.now(timezone.utc):
                    raise ValueError('Existing preservation object is not under an active Compliance lock')
                reserve_download(int(head['ContentLength']))
                subprocess.run(base + ['get-object', '--bucket', bucket, '--key', key, '--version-id', version,
                    str(roundtrip)], check=True, stdout=subprocess.DEVNULL)
                if not digest or sha256(roundtrip) != digest:
                    raise ValueError('Existing preservation roundtrip mismatch')
                reused += 1
                continue
            source = value if isinstance(value, Path) else plain
            if not isinstance(value, Path):
                plain.write_bytes(value)
            encrypted.unlink(missing_ok=True)
            subprocess.run(['age', '-r', os.environ['BACKUP_AGE_RECIPIENT'], '-o', str(encrypted), str(source)], check=True)
            digest = sha256(encrypted)
            until = (datetime.now(timezone.utc) + timedelta(days=365, seconds=1)).replace(microsecond=0).isoformat()
            result = json.loads(subprocess.check_output(base + ['put-object', '--bucket', bucket, '--key', key,
                '--body', str(encrypted), '--metadata', 'sha256=' + digest, '--object-lock-mode', 'COMPLIANCE',
                '--object-lock-retain-until-date', until]))
            version = result['VersionId']
            retention = json.loads(subprocess.check_output(base + ['get-object-retention', '--bucket', bucket,
                '--key', key, '--version-id', version]))['Retention']
            if retention['Mode'] != 'COMPLIANCE' or datetime.fromisoformat(retention['RetainUntilDate'].replace('Z', '+00:00')) < datetime.fromisoformat(until):
                raise ValueError('Preservation lock verification failed: requested=' + until + '; actual=' + str(retention))
            reserve_download(encrypted.stat().st_size)
            subprocess.run(base + ['get-object', '--bucket', bucket, '--key', key, '--version-id', version,
                str(roundtrip)], check=True, stdout=subprocess.DEVNULL)
            if sha256(roundtrip) != digest:
                raise ValueError('Preservation roundtrip mismatch')
            count += 1
    print(f'Preservation: {count} new encrypted objects fully verified; {reused} due historical objects reverified; {plan["not_due"]} historical objects not due today; no deletion performed.', flush=True)
    if plan['deferred_new'] or plan['deferred_due']:
        raise RuntimeError('Archive budget exhausted: new or due records deferred; run is incomplete')
    print('Scheduled verification batch complete. This is not a full archive audit.', flush=True)


if __name__ == '__main__':
    preserve(Path(sys.argv[1]).resolve(), external_only='--external-only' in sys.argv[2:])
