"""Exercise the actual deployment workflow shell, without credentials or production services."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest

WORKFLOW = Path(__file__).resolve().parents[1] / '.github/workflows/products-ubuntu-ceph.yml'


def step(name):
    text = WORKFLOW.read_text(encoding='utf-8')
    block = text.split('      - name: ' + name + '\n', 1)[1].split('\n      - name: ', 1)[0]
    return textwrap.dedent(block.split('        run: |\n', 1)[1]).strip() + '\n'


class Checkout(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.workspace = self.root / 'workflows' / 'workflows'
        self.workspace.mkdir(parents=True)
        self.source = self.root / 'product-pages-agent/product-pages-agent/.git/ppa-runtime/products.conholdate.com'
        self.source.mkdir(parents=True)
        self.site = self.workspace / 'site'
        self.output = self.root / 'output'
        self.output.touch()
        self.git('init', '-q')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('remote', 'add', 'origin', 'https://github.com/conholdate/products.conholdate.com')
        (self.source / 'page.md').write_text('first')
        self.git('add', '.')
        self.git('commit', '-qm', 'first')
        self.sha = self.git('rev-parse', 'HEAD')
        (self.source / 'page.md').write_text('second')
        self.git('commit', '-qam', 'second')
        self.head = self.git('rev-parse', 'HEAD')
        self.env = {**os.environ, 'GITHUB_WORKSPACE':str(self.workspace), 'GITHUB_OUTPUT':str(self.output), 'PPA_CONTENT_COMMIT':self.sha, 'GIT_CONFIG_NOSYSTEM':'1', 'GIT_CONFIG_GLOBAL':os.devnull}

    def git(self, *args, repo=None):
        return subprocess.check_output(['git','-C',str(repo or self.source),*args],text=True).strip()

    def run_step(self, name='Reuse verified local content checkout', **env):
        return subprocess.run(['bash','-c',step(name)], env={**self.env,**env},text=True,capture_output=True)

    def test_exact_commit_and_independent_hardlinks(self):
        result=self.run_step(); self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('reused=true',self.output.read_text())
        self.assertEqual(self.git('rev-parse','HEAD',repo=self.site),self.sha)
        self.assertEqual((self.site/'page.md').read_text(),'first')
        self.assertEqual(self.git('rev-parse','HEAD'),self.head)
        self.assertFalse((self.site/'.git/objects/info/alternates').exists())
        obj=self.git('rev-parse',self.sha+':page.md')
        rel=Path('.git/objects')/obj[:2]/obj[2:]
        self.assertTrue(os.path.samefile(self.source/rel,self.site/rel))
        shutil.rmtree(self.source)
        self.git('fsck','--connectivity-only','--no-dangling',repo=self.site)
        self.assertEqual(self.git('show','HEAD:page.md',repo=self.site),'first')

    def test_missing_source_falls_back(self):
        shutil.rmtree(self.source)
        r=self.run_step(); self.assertEqual(r.returncode,0,r.stderr)
        self.assertNotIn('reused=true',self.output.read_text()); self.assertFalse(self.site.exists())

    def test_missing_commit_falls_back(self):
        r=self.run_step(PPA_CONTENT_COMMIT='a'*40); self.assertEqual(r.returncode,0,r.stderr)
        self.assertNotIn('reused=true',self.output.read_text()); self.assertFalse(self.site.exists())

    def test_blank_manual_commit_falls_back(self):
        r=self.run_step(PPA_CONTENT_COMMIT=''); self.assertEqual(r.returncode,0,r.stderr)
        self.assertFalse(self.site.exists())

    def test_invalid_commit_stops(self):
        self.assertNotEqual(self.run_step(PPA_CONTENT_COMMIT='master').returncode,0)
        self.assertFalse(self.site.exists())

    def test_wrong_origin_stops(self):
        self.git('remote','set-url','origin','https://example.invalid/wrong')
        self.assertNotEqual(self.run_step().returncode,0)
        self.assertFalse(self.site.exists())

    def test_corrupt_reachable_tree_stops(self):
        tree=self.git('rev-parse',self.sha+'^{tree}')
        (self.source/'.git/objects'/tree[:2]/tree[2:]).unlink()
        r=self.run_step(); self.assertNotEqual(r.returncode,0,r.stdout)
        self.assertNotIn('reused=true',self.output.read_text())

    def test_alternate_dependency_falls_back(self):
        p=self.source/'.git/objects/info/alternates'; p.write_text(str(self.root/'other')+'\n')
        r=self.run_step(); self.assertEqual(r.returncode,0,r.stderr)
        self.assertFalse(self.site.exists())

    def test_checkout_mismatch_stops(self):
        self.site.mkdir(); self.git('init','-q',repo=self.site)
        subprocess.check_call(['git','-C',str(self.site),'fetch','-q',str(self.source),self.head])
        self.git('checkout','-q','--detach',self.head,repo=self.site)
        self.assertNotEqual(self.run_step('Verify deployment checkout identity').returncode,0)

    def test_preflight_rejects_ceph_failure_and_wrong_sha(self):
        bin_dir=self.root/'bin'; bin_dir.mkdir()
        curl=bin_dir/'curl'; curl.write_text('#!/bin/sh\nprintf \'{"sha":"%s"}\\n\' "$FAKE_SHA"\n'); curl.chmod(0o755)
        aws=bin_dir/'aws'; aws.write_text('#!/bin/sh\n[ "$AWS_MAX_ATTEMPTS" = 1 ] || exit 9\n[ "$1 $2" = "s3api list-objects-v2" ] || exit 9\n[ "$FAKE_CEPH" = pass ] || exit 254\necho 1\n'); aws.chmod(0o755)
        env=dict(PATH=str(bin_dir)+os.pathsep+os.environ['PATH'],REPO_TOKEN='fake',AWS_ENDPOINT_URL='https://example.invalid',AWS_DEFAULT_REGION='us-east-1',FAKE_SHA=self.sha,FAKE_CEPH='pass')
        name='Verify requested content commit and authenticated Ceph access'
        self.assertEqual(self.run_step(name,**env).returncode,0)
        self.assertNotEqual(self.run_step(name,**{**env,'FAKE_CEPH':'fail'}).returncode,0)
        self.assertNotEqual(self.run_step(name,**{**env,'FAKE_SHA':self.head}).returncode,0)

    def test_workflow_order_and_remote_fallback(self):
        s=WORKFLOW.read_text()
        names=['Verify requested content commit and authenticated Ceph access','Clean runner workspace','Reuse verified local content checkout','Checkout theme repo','Verify deployment checkout identity','Setup Node.js']
        offsets=[s.index('      - name: '+n) for n in names]
        self.assertEqual(offsets,sorted(offsets))
        self.assertIn("if: ${{ steps.local_checkout.outputs.reused != 'true' }}",s)
        self.assertIn('fetch-depth: 0',s)

if __name__=='__main__': unittest.main()
