import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from app.storage import Media

class FakeS3:
    def __init__(self):
        self.versions=[
            {"Key":"cortapramim/sources/x.mp4","VersionId":"new","IsLatest":True},
            {"Key":"cortapramim/sources/x.mp4","VersionId":"old","IsLatest":False},
            {"Key":"cortapramim/sources/x.mp4.extra","VersionId":"other","IsLatest":True}]
        self.deleted=[]
    def get_paginator(self,name): return self
    def paginate(self,**kw): return [{"Versions":list(self.versions)}]
    def delete_object(self,**kw):
        self.deleted.append(kw["VersionId"])
        self.versions=[x for x in self.versions if x["VersionId"]!=kw["VersionId"]]

class TestBackblaze(TestCase):
    def test_version_purge_keeps_latest_and_other_keys(self):
        with tempfile.TemporaryDirectory() as d:
            media=Media(Path(d));media.bucket='test';media.versioned=True
            fake=FakeS3()
            with patch("app.storage.object_client",return_value=fake):
                media._purge_versions(Path(d)/"sources/x.mp4",keep_latest=True)
                self.assertEqual(fake.deleted,["old"])
                media.delete(Path(d)/"sources/x.mp4")
                self.assertEqual(fake.deleted,["old","new"])
                self.assertEqual(len(fake.versions),1)
