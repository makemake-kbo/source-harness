"""example_probe.py -- minimal gdb probe (`tf2h start --probe probes/example_probe.py`).

Logs each shared library as it loads and a heartbeat when the map is
ready, as JSON lines to $PROBE_LOG (default: probe.jsonl next to this
file's ../logs). Replace with your own script via PROBE_SCRIPT; the
only contract is that the script ends by running the inferior (`run`)
or arranging to do so.
"""
import gdb, os, json, time

LOG = os.environ.get('PROBE_LOG', os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', 'logs', 'probe.jsonl'))
OUT = open(LOG, 'a', buffering=1)
T0 = time.time()

def emit(o):
    o['t'] = round(time.time() - T0, 2)
    OUT.write(json.dumps(o) + '\n')

def on_new_objfile(ev):
    if ev.new_objfile and ev.new_objfile.filename:
        emit({'ev': 'module', 'path': ev.new_objfile.filename})

gdb.events.new_objfile.connect(on_new_objfile)
gdb.execute('set breakpoint pending on')
gdb.execute('set pagination off')
_ldlp = os.environ.get('TF2_INFERIOR_LDLP')
if _ldlp:
    gdb.execute('set environment LD_LIBRARY_PATH=%s' % _ldlp)
try:
    gdb.execute('set disable-randomization off')
except Exception:
    pass
emit({'ev': 'probe_loaded'})
print('example_probe loaded', flush=True)
gdb.execute('run')
