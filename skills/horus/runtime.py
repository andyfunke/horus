"""Exact-source role grammar and explicitly selected native execution binding."""
import hashlib, re, shutil, sys
from collections import Counter, defaultdict

def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _refs(raw: str, *, recipients: bool = False) -> list[str]:
    if raw == '-':
        return []
    if recipients and raw == 'owner':
        return ['owner']
    parts = raw.split(',')
    if any(not re.fullmatch(r'\d{2}', item.strip()) for item in parts):
        raise ValueError(f'invalid role references: {raw}')
    return ['P' + item.strip() for item in parts]


def parse_source(source: bytes) -> dict:
    if not isinstance(source, bytes):
        raise TypeError('source must be exact bytes')
    digest = _sha(source)
    result = dict(digest=digest, occurrences=[], roles=[], diagnostics=[])
    try:
        source.decode('utf-8', errors='strict')
    except UnicodeDecodeError as exc:
        result['diagnostics'].append(dict(code='invalid_utf8', start=exc.start, end=exc.end))
        return result
    occurrences = result['occurrences']
    diagnostics = result['diagnostics']
    roles = result['roles']
    seen = Counter()
    rules = defaultdict(list)
    section = 'root'
    offset = 0
    fence = None
    fence_members = []
    for number, raw in enumerate(source.splitlines(keepends=True), 1):
        text = raw.decode('utf-8')
        line = text.strip().lstrip('\ufeff')
        rule_match = re.match(r'^(R\d+)\s+•\s+[^•]+•\s+((?:P\d+\s*)+)\.', line)
        role_match = re.match(r'^\|\s*(P\d+)\s*\|', line)
        marker = re.match(r'^(`{3,}|~{3,})(.*)$', line)
        kind = 'unclassified'
        key = 'span'
        if fence and (rule_match or role_match or line.startswith('## ')):
            diagnostics.append(dict(code='unclosed_control', start=fence_members[0]['start'], end=offset))
            fence = None
            fence_members = []
        if marker:
            kind = 'control'
            if fence and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence) and not marker.group(2).strip():
                if len(fence_members) == 1:
                    diagnostics.append(dict(code='empty_control', start=fence_members[0]['start'], end=offset + len(raw)))
                fence = None
                fence_members = []
            elif not fence:
                fence = marker.group(1)
        elif fence:
            kind = 'control'
        elif line.startswith('#'):
            kind = 'section'
            section = line.lstrip('#').strip()
            key = 'section'
        elif rule_match:
            kind = 'rule'
            key = rule_match.group(1)
        elif role_match:
            kind = 'retired' if role_match.group(1) == 'P50' else 'role'
            key = role_match.group(1)
        elif re.match(r'^\|\s*(Necessity|Sufficiency|Discrimination|Composition|Reconstruction|Closure)\s*\|', line):
            kind = 'judgment'
        elif 'vocabulary' in section.lower() and line.startswith('|'):
            kind = 'vocabulary'
        elif not line:
            kind = 'separator'
        seen[key] += 1
        occurrence = dict(id=f'{key}:{seen[key]}', role=key if kind in ('role','retired') else None, kind=kind, start=offset, end=offset+len(raw), line=number, text=text, section=section, parent='root', revision=digest)
        occurrences.append(occurrence)
        offset += len(raw)
        if fence:
            fence_members.append(occurrence)
        if kind == 'rule':
            for role_ref in re.findall(r'P\d+', rule_match.group(2)):
                rules[role_ref].append(occurrence)
        elif kind == 'role':
            try:
                fields = [field.strip() for field in line[1:-1].split('|')]
                if len(fields) != 6 or fields[3] != '-':
                    raise ValueError('expected six role fields and reserved dash')
                payload = fields[4].split(' ~ ')
                if len(payload) != 9:
                    raise ValueError('expected nine payload fields')
                prerequisites, raw_input, operation, port, recipients, lawful, adverse, guarantee, challenge = payload
                roles.append(dict(role=key, id=occurrence['id'], occurrence=occurrence, owner=fields[1], verb=fields[2], prerequisites=_refs(prerequisites), input=raw_input, operation=operation, port=port, recipients=_refs(recipients, recipients=True), lawful=lawful, adverse=adverse, guarantee=guarantee, challenge=challenge, failure=fields[5], text=text))
            except ValueError as exc:
                diagnostics.append(dict(code='malformed_role', occurrence=occurrence['id'], message=str(exc), start=occurrence['start'], end=occurrence['end']))
    if fence:
        diagnostics.append(dict(code='unclosed_control', start=fence_members[0]['start'], end=len(source)))
    for role in roles:
        role['rules'] = rules[role['role']]
    return result


class Deferred(RuntimeError):
    """A missing prerequisite or unsupported crossing."""


def isolation_command(config, staging):
    mode = config.get("isolation")
    if mode == "direct":
        if config.get("direct_consent") is not True:
            raise Deferred("Direct execution consent is absent")
        # Do not use sys.executable for frozen distributions (it may be the GUI).
        runtime = config.get("python_runtime") or (sys.executable if not getattr(sys, "frozen", False) else None)
        if not runtime:
            raise Deferred("Bundled runtime not configured for direct execution")
        return [runtime]
    if mode == "docker":
        executable = shutil.which("docker")
        image = config.get("docker_image", "")
        if not executable or not re.fullmatch(r"[^\s]+@sha256:[0-9a-f]{64}", image):
            raise Deferred("Docker and an explicitly pinned image are required; no direct fallback")
        return [executable, "run", "--rm", "--pull=never", "--network", "none",
                "--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only",
                "--tmpfs", "/tmp", "--mount",
                f"type=bind,source={staging},target=/app,readonly",
                "-w", "/app", image, "python"]
    raise Deferred("No authorized execution isolation mode")

