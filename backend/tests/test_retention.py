import json, sqlite3, tempfile, unittest, time
from pathlib import Path
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from fastapi import HTTPException
from app.retention import StoragePolicy, DEFAULT, tier, confirmed, protected

class FakeMedia:
    def __init__(self,root): self.root=root; self.objects={}; self.fail=False
    def save(self,path): self.objects[str(path)]=path.read_bytes(); return path
    def delete(self,path):
        if self.fail: raise OSError("offline")
        self.objects.pop(str(path),None); path.unlink(missing_ok=True)

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)
        (self.root/'sources').mkdir(); (self.root/'clips').mkdir()
        self.media=FakeMedia(self.root)
        @contextmanager
        def db():
            con=sqlite3.connect(self.root/'db',timeout=10); con.row_factory=sqlite3.Row
            try:
                with con: yield con
            finally: con.close()
        self.db=db
        self.policy=StoragePolicy(db,None,self.media,True)
        with db() as con:
            con.executescript("CREATE TABLE processing(id TEXT,owner TEXT,status TEXT);CREATE TABLE clips(owner TEXT,data TEXT);")
            self.policy.init(con)
        self.policy.update({"capacity_bytes":1_000_000,"restricted_upload_bytes":50_000})
    def tearDown(self): self.tmp.cleanup()
    def save(self,name,owner='a',size=10000,dedup=False,folder='sources'):
        p=self.root/folder/name;p.write_bytes(b'x'*size)
        return self.policy.save(p,owner,dedup=dedup)
    def expire(self):
        with self.db() as c: c.execute("UPDATE storage_files SET expires=?",(time.time()-1,))
    def job(self,status,**extra):
        with self.db() as c: c.execute("INSERT INTO clips VALUES(?,?)",('a',json.dumps({"status":status,"source_file":"x.mp4",**extra})))
    def test_tiers(self):
        for n,days in [(0,5),(700,4),(800,3),(900,1),(950,1)]:
            self.assertEqual(tier(DEFAULT,n*1_000_0000)[1],days)
    def test_dedup_isolation(self):
        p=self.save('a.mp4',dedup=True)
        self.assertEqual(self.save('b.mp4',dedup=True),p)
        self.assertNotEqual(self.save('c.mp4','b',dedup=True),p)
        self.assertIsNone(self.policy.file_info('b',p))
    def test_schedule_protected(self):
        self.save('x.mp4');self.expire();self.job('Agendado',publication={'publish_at':'2027-02-01'})
        self.assertEqual(self.policy.cleanup()['deleted'],0)
        with self.assertRaises(HTTPException): self.policy.cleanup('sources/x.mp4','a')
    def test_confirmed_delete(self):
        self.save('x.mp4');self.job('Publicado',publication={'youtube_id':'test','upload_status':'processed'})
        self.assertEqual(self.policy.cleanup()['deleted'],1)
    def test_partial_and_processing(self):
        self.save('x.mp4');self.expire();self.job('Publicado',publications={'youtube':{'ok':True,'id':'test','status':'processed'},'tiktok':{'ok':True,'status':'PROCESSING'}})
        self.assertEqual(self.policy.cleanup()['deleted'],0)
    def test_concurrent_reservations(self):
        def reserve(i):
            try: self.policy.reserve_upload(str(i),str(i),600000);return True
            except HTTPException: return False
        with ThreadPoolExecutor(2) as ex: self.assertEqual(sum(ex.map(reserve,range(2))),1)
    def test_preserved_expiry(self):
        p=self.save('x.mp4');expiry=self.policy.file_info('a',p)['expires']
        self.policy.update({'days_normal':4})
        self.assertEqual(self.policy.file_info('a',p)['expires'],expiry)
    def test_failed_delete(self):
        self.save('x.mp4');self.expire();self.media.fail=True
        self.assertEqual(self.policy.cleanup()['failed'],1)
        self.assertEqual(self.policy.summary()['used_bytes'],10000)
        self.media.fail=False
        self.assertEqual(self.policy.cleanup()['deleted'],1)
    def test_processing_protection(self):
        self.save('x.mp4');self.expire()
        with self.db() as c: c.execute("INSERT INTO processing VALUES('1','a','running')")
        self.assertEqual(self.policy.cleanup()['deleted'],0)
    def test_reopen_inventory(self):
        p=self.save('x.mp4')
        other=StoragePolicy(self.db,None,self.media,True)
        self.assertEqual(other.file_info('a',p)['size_bytes'],10000)
if __name__=='__main__': unittest.main()
