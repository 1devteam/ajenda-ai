"""TGSE-012 experimental call-boundary observer; synthetic composition only."""
from __future__ import annotations
import argparse
import resource
from functools import lru_cache
from collections import Counter
import dis
import types
import gzip
import time
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from types import FrameType
from typing import Any

PIN = '1515b2f2393322fa78fec2c7e7212489d61631ff213613afc8dbd411677d6253'
CASES = (
    'Find three HVAC companies in Dallas using local fixture data only.',
    'Find 3 HVAC companies in Dallas. Do not qualify prospects. Return company name, official website, business address, services offered and supporting source URLs. If fewer than three are verified, return those verified.',
)

def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def snapshot(value: Any, depth: int = 0) -> Any:
    """Bounded structural observation; never invoke application serializers."""
    if type(value) in (str, int, float, bool, type(None)):
        return value if type(value) is not str or len(value) <= 8192 else {'truncated_string_sha256': digest(value)}
    if depth >= 12:
        return {'opaque': type(value).__name__, 'reason': 'depth_limit'}
    if type(value) in (list, tuple):
        return {'items': [snapshot(v, depth+1) for v in value[:100]], 'length': len(value)}
    if type(value) is dict:
        return {'fields': {k: snapshot(v, depth+1) for k,v in list(value.items())[:100] if type(k) is str}, 'length': len(value)}
    if type(value).__module__.startswith('backend.'):
        fields = {}
        try:
            state = object.__getattribute__(value, '__dict__')
        except AttributeError:
            state = None
        if type(state) is dict:
            fields.update(state)
        # Read only native slot descriptors, never properties or serializers.
        for cls in type(value).__mro__:
            for name, descriptor in vars(cls).items():
                if type(descriptor) is types.MemberDescriptorType and name not in fields:
                    try:
                        fields[name] = descriptor.__get__(value, type(value))
                    except AttributeError:
                        continue
        if fields or state is not None:
            return {'type': type(value).__name__, 'state': snapshot(fields, depth+1)}

    return {'opaque': type(value).__name__}


class IdentityLineage:
    """Track exact object identity, not equality; retain references to prevent ID reuse.

    Only backend structured objects are tracked. A returned object subsequently
    present in an argument is evidence of transfer, not proof of field use.
    """
    def __init__(self, limit: int = 50000) -> None:
        self.limit = limit
        self.objects: dict[int, tuple[Any, int]] = {}
        self.outputs: dict[int, tuple[int, str, int]] = {}
        self.omitted = 0
        self.sequence = 0

    def scan(self, value: Any, path: str = '$', depth: int = 0,
             ancestors: frozenset[int] = frozenset()):
        if depth >= 12 or id(value) in ancestors:
            return
        ancestors = ancestors | {id(value)}
        if type(value) in (list, tuple):
            for i, child in enumerate(value[:100]):
                yield from self.scan(child, f'{path}[{i}]', depth+1, ancestors)
        elif type(value) is dict:
            for key, child in list(value.items())[:100]:
                if type(key) is str:
                    yield from self.scan(child, path+'.'+key, depth+1, ancestors)
        elif type(value).__module__.startswith('backend.'):
            key = id(value)
            if key not in self.objects:
                if len(self.objects) >= self.limit:
                    self.omitted += 1
                    return
                self.objects[key] = (value, len(self.objects)+1)
            yield self.objects[key][1], path
            fields = {}
            try:
                state = object.__getattribute__(value, '__dict__')
                if type(state) is dict:
                    fields.update(state)
            except AttributeError:
                pass
            for cls in type(value).__mro__:
                for name, descriptor in vars(cls).items():
                    if type(descriptor) is types.MemberDescriptorType and name not in fields:
                        try:
                            fields[name] = descriptor.__get__(value, type(value))
                        except AttributeError:
                            pass
            yield from self.scan(fields, path, depth+1, ancestors)

    def receive(self, arguments: dict) -> list[dict]:
        edges = []
        for token, path in self.scan(arguments):
            if token in self.outputs:
                producer, output_path, sequence = self.outputs[token]
                edges.append(dict(object_token=token, producer=producer,
                                  output_path=output_path, input_path=path,
                                  producer_sequence=sequence,
                                  evidence='same_live_object'))
        return edges

    def publish(self, value: Any, invocation: int) -> list[dict]:
        records = []
        for token, path in self.scan(value):
            previous = self.outputs.get(token)
            records.append(dict(object_token=token, path=path,
                                previous_producer=previous[0] if previous else None))
            self.outputs[token] = (invocation, path, self.sequence)
        return records


class Shadow:
    """Stream call segments; generator yields are not terminal returns."""
    def __init__(self, root: Path, stream: Any) -> None:
        self.root = str(root / 'backend') + os.sep
        self.stream = stream
        self.active: dict[int, tuple[int, dict]] = {}
        self.errors = 0
        self.dropped = 0
        self.calls = 0
        self.completed = 0
        self.counts: Counter = Counter()
        self.lineage = IdentityLineage()

    def observe(self, frame: FrameType, event: str, arg: Any) -> None:
        if event not in ('call', 'return') or not frame.f_code.co_filename.startswith(self.root):
            return
        try:
            code = frame.f_code
            self.lineage.sequence += 1
            if event == 'call':
                index = self.calls
                self.calls += 1
                parent = frame.f_back
                while parent is not None and id(parent) not in self.active:
                    parent = parent.f_back
                count = code.co_argcount + code.co_kwonlyargcount + bool(code.co_flags & 4) + bool(code.co_flags & 8)
                args = {k: snapshot(frame.f_locals[k]) for k in code.co_varnames[:count] if k in frame.f_locals and k not in ('self','cls')}
                record = {'id': index, 'parent': self.active[id(parent)][0] if parent is not None else None, 'file': code.co_filename[len(self.root):], 'function': code.co_qualname, 'line': code.co_firstlineno, 'inputs': args, 'input_sha256': digest(args)}
                raw_args = {k: frame.f_locals[k] for k in code.co_varnames[:count] if k in frame.f_locals and k not in ('self','cls')}
                record.update(entry_sequence=self.lineage.sequence, identity_transfers=self.lineage.receive(raw_args))
                self.active[id(frame)] = (index, record)
            else:
                entry = self.active.pop(id(frame), None)
                if entry is None:
                    return
                _, record = entry
                opcode = dis.opname[code.co_code[frame.f_lasti]] if frame.f_lasti >= 0 else 'UNKNOWN'
                output = snapshot(arg)
                record.update(output=output, output_sha256=digest(output), exit_opcode=opcode, exit_kind='yield' if opcode.startswith('YIELD') else 'return' if opcode.startswith('RETURN') else 'unwind_or_unknown')
                record.update(exit_sequence=self.lineage.sequence, identity_outputs=self.lineage.publish(arg, record['id']) if record['exit_kind'] in ('return','yield') else [])
                self.stream.write(json.dumps(record, ensure_ascii=True)+'\n')
                self.completed += 1
                self.counts[(record['file'],record['function'])] += 1
        except Exception:
            self.errors += 1



@lru_cache(maxsize=None)
def instructions(code):
    return {i.offset: i for i in dis.get_instructions(code)}

class TransformationObserver(Shadow):
    """Record executed instructions and local transitions, not inferred causality."""
    def __init__(self, root, stream, detail):
        super().__init__(root, stream)
        self.detail = detail
        self.events = 0
        self.trace_errors = 0
        self.locals_before = {}
        self.executed = Counter()
        self.kind_counts = Counter()
        self.uncorrelated = 0
        self.limit = 5_000_000
        self.omitted_events = 0

    def emit(self, record):
        if self.events >= self.limit:
            self.omitted_events += 1
            return
        self.events += 1
        self.kind_counts[record['kind']] += 1
        if record['invocation'] is None:
            self.uncorrelated += 1
        record['event_id'] = self.events
        self.detail.write(json.dumps(record, ensure_ascii=True)+'\n')

    def trace(self, frame, event, arg):
        if not frame.f_code.co_filename.startswith(self.root):
            return None
        try:
            key = id(frame)
            code = frame.f_code
            if event == 'call':
                self.observe(frame, 'call', arg)
                frame.f_trace_opcodes = True
                self.locals_before[key] = {}
            base = dict(frame_token=self.active.get(key, (None,))[0], file=code.co_filename[len(self.root):],
                        function=code.co_qualname, line=frame.f_lineno,
                        offset=frame.f_lasti, profile_sequence=self.lineage.sequence,
                        invocation=self.active.get(key, (None,))[0])
            if event == 'opcode':
                ins = instructions(code).get(frame.f_lasti)
                if ins is not None:
                    self.executed[ins.opname] += 1
                    self.emit(dict(base, kind='opcode', opcode=ins.opname,
                                   operand=ins.argrepr))
            elif event in ('line', 'return', 'exception', 'call'):
                current = {k: snapshot(v) for k,v in frame.f_locals.items() if k not in ('self','cls')}
                hashes = {k: digest(v) for k,v in current.items()}
                previous = self.locals_before.get(key, {})
                changed = {k:v for k,v in current.items() if hashes[k] != previous.get(k)}
                removed = sorted(previous.keys()-hashes.keys())
                self.locals_before[key] = hashes
                self.emit(dict(base, kind=event, changed=changed, removed=removed,
                               exception_type=arg[0].__name__ if event=='exception' else None))
                if event == 'return':
                    self.locals_before.pop(key, None)
                    self.observe(frame, 'return', arg)
        except Exception:
            self.trace_errors += 1
        return self.trace

def run_case(root: Path, index: int, traced: bool, evidence: Path) -> None:
    sys.path.insert(0, str(root))
    from backend.services.mission_composition.service import MissionCompositionService
    stream = gzip.open(evidence, "xt", encoding="utf-8")
    detail = gzip.open(str(evidence)+".operations.gz", "xt", encoding="utf-8")
    observer = TransformationObserver(root, stream, detail)
    started = time.monotonic()
    if traced:
        sys._getframe().f_trace_opcodes = True
        sys.settrace(observer.trace)
    try:
        record = MissionCompositionService(db=None).compose(tenant_id='tgse-006', instruction=CASES[index], interpretation_thread_id='tgse-006-thread')
    finally:
        sys.settrace(None)
        sys.setprofile(None)
        stream.close()
        detail.close()
    fields = ('intent','allowed_actions','forbidden_actions','planned_steps','clarifications','ready_to_start')
    outcome = record.model_dump(mode='json', include=set(fields))
    print(json.dumps({'outcome': outcome, 'calls': observer.calls, 'completed': observer.completed, 'active': len(observer.active), 'elapsed_seconds': time.monotonic()-started, 'functions': [{'file': k[0], 'function': k[1], 'count': v} for k,v in observer.counts.most_common()], 'observer_errors': observer.errors, 'dropped_calls': observer.dropped, 'identity_objects': len(observer.lineage.objects), 'identity_omissions': observer.lineage.omitted, 'operation_events': observer.events, 'operation_omissions': observer.omitted_events, 'trace_errors': observer.trace_errors, 'uncorrelated': observer.uncorrelated, 'kind_counts': dict(observer.kind_counts), 'opcode_counts': dict(observer.executed), 'peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}))


def validate_evidence(path: Path, observed: dict) -> dict:
    """Independently reconcile call and operation streams; reject broken references."""
    calls = {}
    with gzip.open(path, 'rt', encoding='utf-8') as stream:
        for line in stream:
            r = json.loads(line)
            if r['id'] in calls or digest(r['inputs']) != r['input_sha256'] or digest(r['output']) != r['output_sha256']:
                raise ValueError('Invalid call record')
            calls[r['id']] = r
    if set(calls) != set(range(observed['calls'])):
        raise ValueError('Call sequence mismatch')
    for r in calls.values():
        if r['parent'] is not None:
            parent = calls[r['parent']]
            if not parent['entry_sequence'] < r['entry_sequence'] < r['exit_sequence'] < parent['exit_sequence']:
                raise ValueError('Invalid parent lifetime')
        for edge in r['identity_transfers']:
            producer = calls[edge['producer']]
            if not producer['exit_sequence'] == edge['producer_sequence'] < r['entry_sequence'] or not any(o['object_token'] == edge['object_token'] and o['path'] == edge['output_path'] for o in producer['identity_outputs']):
                raise ValueError('Invalid identity edge')
    active = set()
    seen = set()
    counts = Counter()
    with gzip.open(str(path)+'.operations.gz', 'rt', encoding='utf-8') as stream:
        for n, line in enumerate(stream, 1):
            r = json.loads(line)
            i, kind = r['invocation'], r['kind']
            if r['event_id'] != n or i not in calls or r['frame_token'] != i:
                raise ValueError('Invalid operation correlation')
            if (r['file'], r['function']) != (calls[i]['file'], calls[i]['function']):
                raise ValueError('Invalid operation source')
            if kind == 'call':
                if i in seen: raise ValueError('Duplicate entry')
                seen.add(i)
                active.add(i)
            elif i not in active:
                raise ValueError('Operation outside invocation')
            if kind == 'return': active.remove(i)
            counts[kind] += 1
    if active or seen != set(calls) or dict(counts) != observed['kind_counts'] or sum(counts.values()) != observed['operation_events'] or not counts['opcode']:
        raise ValueError('Incomplete operation stream')
    return {'validated_calls': len(calls), 'validated_operations': sum(counts.values()), 'sha256': {p.name: hashlib.file_digest(p.open('rb'), 'sha256').hexdigest() for p in (path, Path(str(path)+'.operations.gz'))}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    if hashlib.sha256(args.archive.read_bytes()).hexdigest() != PIN:
        raise SystemExit('Baseline hash mismatch')
    report = {'experiment': 'TGSE-012', 'baseline_sha256': PIN, 'authority': False, 'scope': 'single-thread synthetic composition', 'cases': []}
    dest = Path('reports').resolve() / ('tgse-012-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    dest.mkdir(parents=True, exist_ok=False, mode=0o700)
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='tgse012-') as tmp:
        base = Path(tmp)
        with tarfile.open(args.archive) as archive:
            archive.extractall(base, filter='data')
        root = base / 'source'
        manifest = json.loads((base/'baseline/source-manifest.json').read_text())
        for entry in manifest:
            data = (root/entry['path']).read_bytes()
            if len(data) != entry['bytes'] or hashlib.sha256(data).hexdigest() != entry['sha256']:
                raise SystemExit('Source manifest mismatch: '+entry['path'])
        for index, instruction in enumerate(CASES):
            results = []
            for traced in (False, True):
                env = {'PATH': os.defpath, 'HOME': tmp, 'TMPDIR': tmp, 'LANG': 'C.UTF-8'}
                proc = subprocess.run([sys.executable, '-I', '-B', str(Path(__file__).resolve()), '--child', str(root), str(index), str(int(traced)), str(dest / f"case-{index+1}-{int(traced)}.jsonl.gz")], cwd=root, env=env, capture_output=True, text=True, timeout=1800)
                if proc.returncode:
                    raise SystemExit(proc.stderr[-12000:])
                results.append(json.loads(proc.stdout.splitlines()[-1]))
            control, observed = results
            same = control['outcome'] == observed['outcome']
            observed['integrity'] = validate_evidence(dest / f'case-{index+1}-1.jsonl.gz', observed)
            report['cases'].append({'instruction': instruction, 'selected_outcomes_equal': same, 'control': control['outcome'], 'observed': observed})
            print(f'Case {index+1}: {observed["calls"]} calls; selected outcomes equal={same}; observer errors={observed["observer_errors"]}; dropped={observed["dropped_calls"]}')
    path = dest / 'summary.json'
    with path.open('x') as stream:
        json.dump(report, stream, indent=2)
    print(path)
    if not all(c['selected_outcomes_equal'] and not c['observed']['observer_errors'] and not c['observed']['dropped_calls'] and c['observed']['calls'] == c['observed']['completed'] and not c['observed']['active'] and not c['observed']['identity_omissions'] and not c['observed']['operation_omissions'] and not c['observed']['trace_errors'] and not c['observed']['uncorrelated'] and c['observed']['kind_counts'].get('opcode',0) > 0 and c['observed']['kind_counts'].get('call',0) == c['observed']['calls'] and c['observed']['kind_counts'].get('return',0) == c['observed']['completed'] for c in report['cases']):
        raise SystemExit(1)

if __name__ == '__main__':
    if len(sys.argv) == 6 and sys.argv[1] == '--child':
        run_case(Path(sys.argv[2]), int(sys.argv[3]), bool(int(sys.argv[4])), Path(sys.argv[5]))
    else:
        main()
