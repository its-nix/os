import unittest

from deploy.verify import preview


REF = 'a' * 40
IMAGE = 'registry.example/venture/web:pr-42@sha256:' + 'b' * 64
RUN = 'c' * 12
PROJECT = f'verify-pr-42-{"a" * 12}-{RUN}'
NOW = 1_800_000_000
CONTAINER = 'd' * 64


class PreviewTests(unittest.TestCase):
    def test_project_name_binds_pr_commit_and_run(self):
        self.assertEqual(preview.project_name(42, REF, RUN), PROJECT)
        for values in ((0, REF, RUN), (42, 'main', RUN), (42, REF, '../invalid')):
            with self.subTest(values=values), self.assertRaises(ValueError):
                preview.project_name(*values)

    def test_preview_uses_pinned_image_and_bounded_ttl(self):
        env = preview.preview_env(42, REF, IMAGE, 60, NOW, RUN)
        self.assertEqual(env['PREVIEW_IMAGE'], IMAGE)
        self.assertEqual(env['PREVIEW_PROJECT'], PROJECT)
        self.assertEqual(env['PREVIEW_EXPIRES_AT'], str(NOW + 3600))
        for image, ttl in ((IMAGE.split('@')[0], 60), ('-option:tag@sha256:' + 'b' * 64, 60),
                           (IMAGE, 0), (IMAGE, 1441), (IMAGE, 1.5)):
            with self.subTest(image=image, ttl=ttl), self.assertRaises(ValueError):
                preview.preview_env(42, REF, image, ttl, NOW, RUN)

    def test_reaper_only_selects_expired_containers_owned_by_the_template(self):
        labels = {
            'io.nix.factory.preview': 'v1',
            'io.nix.factory.preview.pr': '42',
            'io.nix.factory.preview.ref': REF,
            'io.nix.factory.preview.run': RUN,
            'io.nix.factory.preview.expires-at': str(NOW),
            'com.docker.compose.project': PROJECT,
            'com.docker.compose.service': 'app',
            'com.docker.compose.oneoff': 'False',
        }
        self.assertTrue(preview.is_expired_preview(CONTAINER, labels, NOW))
        for key, value in {
            'io.nix.factory.preview': 'other',
            'io.nix.factory.preview.pr': '43',
            'io.nix.factory.preview.ref': 'b' * 40,
            'io.nix.factory.preview.run': '',
            'io.nix.factory.preview.expires-at': str(NOW + 1),
            'com.docker.compose.project': 'nixos',
            'com.docker.compose.service': 'unrelated',
            'com.docker.compose.oneoff': 'True',
        }.items():
            with self.subTest(key=key):
                self.assertFalse(preview.is_expired_preview(CONTAINER, dict(labels, **{key: value}), NOW))
                self.assertFalse(preview.is_expired_preview(CONTAINER, {k: v for k, v in labels.items() if k != key}, NOW))
        self.assertFalse(preview.is_expired_preview('partial-id', labels, NOW))
        self.assertFalse(preview.is_expired_preview(CONTAINER, dict(labels, **{'io.nix.factory.preview.expires-at': '0'}), NOW))
