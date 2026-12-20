#!/usr/bin/env python3
"""Exercise the XeGfx LinuxKPI overlay and its CK implementation in userspace."""
import os
from pathlib import Path
import subprocess
import tempfile

from test_resource_contract import replay, source


def main():
    if not os.environ.get('FLMH_CANARY_PINS') or not os.environ.get('XEGFX_SRC'):
        print('SKIP XeGfx RCU (set FLMH_CANARY_PINS and XEGFX_SRC for offline replay)')
        return
    headers = Path(os.environ['XEGFX_SRC']).resolve() / 'freebsd/sys/contrib/ck/include'
    with tempfile.TemporaryDirectory(prefix='xegfx-rcu-') as tmp:
        dest = Path(tmp)
        replay(dest)
        gpu = dest / 'core/gpu'
        overlay = gpu / 'xkpi'
        excluded = [line.split('#')[0].strip() for line in (overlay / 'exclude.txt').read_text().splitlines()]
        if excluded.count('linux_rcu.c') != 1:
            raise RuntimeError('expected a single LinuxKPI RCU replacement')
        fbsd = gpu / 'xegfx/shim/src/fbsd'
        sched = source(fbsd / 'xg_sched.c')
        rcu = (overlay / 'src/lkpi/linux_rcu.c').read_text()
        # Compile all code below the OS headers. Undeclared calls into the
        # scheduler (including thread_lock) must fail at compile time.
        (dest / 'production.inc').write_text(
            sched('void\nxg_sched_pin(', 'void\nsched_unbind(') +
            sched('#define XG_CK_GRACE', '/* ---- group task queues') +
            rcu[rcu.index('#ifdef CONFIG_NO_RCU_SKIP'):])
        subprocess.run(['clang', '-O2', '-std=gnu11', '-pthread', '-fno-modules',
                        '-Wall', '-Wextra', '-Wno-unused-parameter', '-Werror',
                        '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                        '-I', headers, '-iquote', dest, Path(__file__).with_name('xegfx_rcu.c').resolve(),
                        '-o', 'rcu'], cwd=dest, check=True, timeout=30)
        subprocess.run([dest / 'rcu'], cwd=dest, check=True, timeout=20)


if __name__ == '__main__':
    main()
