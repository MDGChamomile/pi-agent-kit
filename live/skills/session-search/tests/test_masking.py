"""Evidence is masked in full before it is normalized and shortened."""
import json
import time
import unittest

from support import session_masking


def excerpt(raw, limit=session_masking.MAX_EVIDENCE_CHARS, queries=()):
    return session_masking.mask_and_shorten_with_metadata(raw, limit, queries)[0]


class MaskingTests(unittest.TestCase):
    def test_quoted_secrets_are_masked_in_full(self):
        cases = (
            ('password="FAKE FIRST SECOND" visible', 'password=[REDACTED] visible'),
            ("passwd='FAKE FIRST; SECOND' visible", 'passwd=[REDACTED] visible'),
            ('{"password": "FAKE FIRST SECOND"}', '{"password": [REDACTED]}'),
            (r'password="FAKE\" SECOND" visible', 'password=[REDACTED] visible'),
            (r"secret='FAKE\' SECOND' visible", 'secret=[REDACTED] visible'),
            ('token="FAKE\nSECOND" visible', 'token=[REDACTED] visible'),
            ('password="FAKE FIRST SECOND', 'password=[REDACTED]'),
            ('password="FAKE FIRST' + '\\', 'password=[REDACTED]'),
            ("secret='FAKE FIRST" + '\\', 'secret=[REDACTED]'),
            ('token=FAKE_VALUE visible', 'token=[REDACTED] visible'),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(excerpt(raw), expected)
        raw = 'prefix ' * 100 + ' password="' + 'FAKE_SECRET ' * 100 + '" visible-target'
        evidence = excerpt(raw, queries=('FAKE_SECRET', 'visible-target'))
        self.assertNotIn('FAKE_SECRET', evidence)
        self.assertIn('visible-target', evidence)
        self.assertLessEqual(len(evidence), session_masking.MAX_EVIDENCE_CHARS)

    def test_cookie_headers_are_masked_before_whitespace_collapses(self):
        cases = (
            'Cookie: session=FAKE_A; sid=FAKE_B',
            'set-cookie: session=FAKE_A; Path=/; HttpOnly',
            'Cookie: session=FAKE_A;\r\n\tsid=FAKE_B',
            'Cookie: session=FAKE_A\nSet-Cookie: sid=FAKE_B; Secure',
            '{"Cookie": "session=FAKE_A; sid=FAKE_B"}',
            '{"Set-Cookie": "session=FAKE_A; Path=/"}',
        )
        for raw in cases:
            with self.subTest(raw=raw):
                evidence = excerpt(raw + '\nVisible: keep-me')
                self.assertNotIn('FAKE_', evidence)
                self.assertIn('[REDACTED]', evidence)
                self.assertIn('Visible: keep-me', evidence)

    def test_authorization_is_masked_to_its_boundary_for_any_scheme(self):
        cases = (
            ('curl -H "Authorization: token FAKE" https://x -v', 'curl -H "Authorization: [REDACTED]" https://x -v'),
            ("curl -H 'Authorization: Digest username=\"FAKE\", response = \"FAKE\"' x", "curl -H 'Authorization: [REDACTED]' x"),
            (r'curl -H "Authorization: Digest a=\"FAKE\", b=\"FAKE\"" x', 'curl -H "Authorization: [REDACTED]" x'),
            ('Use `Authorization: token FAKE` here', 'Use `Authorization: [REDACTED]` here'),
            ('Proxy-Authorization: ApiKey FAKE', 'Proxy-Authorization: [REDACTED]'),
            ('X-Goog-Authorization: Token FAKE', 'X-Goog-Authorization: [REDACTED]'),
            ('Authorization: AWS4-HMAC-SHA256 Credential=FAKE, Signature=FAKE', 'Authorization: [REDACTED]'),
            ('Authorization: Digest a="u"; response = "FAKE"', 'Authorization: [REDACTED]'),
            (r'Authorization: Digest a="x\"y", b="FAKE"', 'Authorization: [REDACTED]'),
            ('Authorization: Digest a="FAKE', 'Authorization: [REDACTED]'),
            ('Authorization: Token "FAKE"', 'Authorization: [REDACTED]'),
            ('{Authorization: `token FAKE`}', '{Authorization: [REDACTED]'),
            # Evidence recorded by an earlier version may already be half masked.
            ('Authorization: [REDACTED] FAKE', 'Authorization: [REDACTED]'),
            ('Authorization: Token\r\n\tFAKE\nHost: x', 'Authorization: [REDACTED]\nHost: x'),
            ('Authorization:\r\n Token FAKE\nHost: x', 'Authorization:[REDACTED]\nHost: x'),
            ('h:\n  Authorization: token FAKE\n  Accept: x', 'h:\n  Authorization: [REDACTED]\n  Accept: x'),
            (r'GET /\nAuthorization: token FAKE', r'GET /\nAuthorization: [REDACTED]'),
            ('{"Authorization": "Token FAKE", "url": "x"}', '{"Authorization": [REDACTED], "url": "x"}'),
            # A shell line continuation or a folded value keeps the header going.
            ('curl -H "Authorization: Bearer a\\\nFAKE" https://x -v', 'curl -H "Authorization: [REDACTED]" https://x -v'),
            ("curl -H 'Authorization: Token\\\r\n FAKE' https://x", "curl -H 'Authorization: [REDACTED]' https://x"),
            ('Authorization:\n  Token\n  FAKE\nAccept: x', 'Authorization:[REDACTED]\nAccept: x'),
            ('Authorization:\r\n\tToken\r\n\tFAKE\r\nAccept: x', 'Authorization:[REDACTED]\r\nAccept: x'),
            # An unquoted shell argument can continue on the next line, up to the first unescaped space.
            ('curl -H Authorization:Token\\ FAKE\\\nFAKE https://x -v', 'curl -H Authorization:[REDACTED] https://x -v'),
            ('authorization:\n  mode: x\n  other: visible', 'authorization:\n  [REDACTED] x\n  other: visible'),
            # Name and value as two arguments or as a pair.
            ('h.set("Authorization", "Token FAKE") // visible', 'h.set("Authorization", [REDACTED]) // visible'),
            ("[['proxy-authorization','Digest a=\"FAKE\"'], 'visible']", "[['proxy-authorization',[REDACTED]], 'visible']"),
            (r'{\"js\": \"h.set(\\\"Authorization\\\", \\\"Token FAKE\\\")\"}', r'{\"js\": \"h.set(\\\"Authorization\\\", [REDACTED])\"}'),
            ('h.set("Authorization", " Token FAKE"); // visible', 'h.set("Authorization", [REDACTED]); // visible'),
            ("h.set('Authorization', 'Token \"FAKE\"'); // visible", "h.set('Authorization', [REDACTED]); // visible"),
            ('allow: ["Authorization", "Content-Type"]', 'allow: ["Authorization", "Content-Type"]'),
            ('preauthorization: reason visible', 'preauthorization: [REDACTED] visible'),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(session_masking.mask_secrets(raw), expected)

    def test_secrets_in_escaped_text_and_plain_assignments_are_masked(self):
        cases = (
            (r'{"a": "{\"password\": \"FAKE one\", \"b\": \"visible\"}"}', r'{"a": "{\"password\": [REDACTED], \"b\": \"visible\"}"}'),
            (r'{\\\"api_key\\\": \\\"FAKE\\\", x}', r'{\\\"api_key\\\": [REDACTED], x}'),
            (r'{\"token\": \"FAKE \\\"FAKE\\\" FAKE\", x}', r'{\"token\": [REDACTED], x}'),
            (r'{\"password\": 12345, x}', r'{\"password\": [REDACTED], x}'),
            (r'export PASSWORD=\"FAKE two\" visible', r'export PASSWORD=[REDACTED] visible'),
            (r'{\"password\": \"FAKE', r'{\"password\": [REDACTED]'),
            ('AUTHORIZATION=Token FAKE\nvisible', 'AUTHORIZATION=[REDACTED]\nvisible'),
            ('authorization = token FAKE visible', 'authorization = [REDACTED] visible'),
            ('auth: token FAKE visible', 'auth: [REDACTED] visible'),
            ('{"auth": token FAKE}', '{"auth": [REDACTED]'),
            ('proxy_auth = Token\tFAKE\nvisible', 'proxy_auth = [REDACTED]\nvisible'),
            ('auth: Digest a="u", response = "FAKE"\nvisible', 'auth: [REDACTED]\nvisible'),
            ('Authorization:\n\ntoken FAKE\nvisible', 'Authorization:\n\n[REDACTED]\nvisible'),
            ('auth: enabled password: "FAKE one" visible', 'auth: [REDACTED] [REDACTED] visible'),
            ('auth: enabled ;password: FAKE visible', 'auth: [REDACTED] [REDACTED] visible'),
            ('auth: token FAKE,password: FAKE visible', 'auth: [REDACTED] [REDACTED] visible'),
            (r'auth: token FAKE\npassword: FAKE visible', 'auth: [REDACTED] [REDACTED] visible'),
            ('auth: Token "FAKE one" visible', 'auth: [REDACTED] visible'),
            ("AUTHORIZATION=Token 'FAKE one' visible", 'AUTHORIZATION=[REDACTED] visible'),
            ('auth: Token "FAKE', 'auth: [REDACTED]'),
            (r'auth: Token \"FAKE one\" visible', 'auth: [REDACTED] visible'),
            ('auth: ok " password="FAKE"', 'auth: [REDACTED]'),
            ('auth: Digest username="u", password="FAKE", response="FAKE"\nvisible', 'auth: [REDACTED]\nvisible'),
            (r'auth: Digest a=\"u\", password=\"FAKE\", response=\"FAKE\"', 'auth: [REDACTED]'),
            ('auth: Digest a=1,\n  password="FAKE\nFAKE",\n  response="FAKE"\nvisible', 'auth: [REDACTED]\nvisible'),
            ('Authorization:\n\nDigest a=1, password="FAKE\nFAKE', 'Authorization:\n\n[REDACTED]'),
            ('auth: Digest a=1 password="FAKE\nFAKE" visible', 'auth: [REDACTED] visible'),
            ('auth: OAuth oauth_token="FAKE", oauth_signature="FAKE" visible', 'auth: [REDACTED] visible'),
            ("curl -H 'auth: Digest a=\"FAKE\"; b = \"FAKE\"' visible", "curl -H 'auth: [REDACTED]' visible"),
            ('feat(auth): visible words by author: visible', 'feat(auth): visible words by author: visible'),
            ('AUTHORIZATION="Token FAKE" visible', 'AUTHORIZATION=[REDACTED] visible'),
            ('if authorization == "x": pass', 'if authorization =[REDACTED] "x": pass'),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(session_masking.mask_secrets(raw), expected)

    def test_a_secret_stays_masked_where_another_rule_ends_inside_it(self):
        cases = (
            ('Authorization:\n  Digest\n  password="FAKE\nFAKE"\nAccept: x', 'Authorization:[REDACTED]\nAccept: x'),
            ('Authorization:\n  Digest\n  password="FAKE\n  FAKE"\nAccept: x', 'Authorization:[REDACTED]\nAccept: x'),
            ('Cookie: a=1; token="FAKE\nFAKE" visible', 'Cookie: [REDACTED] visible'),
            ('Authorization: Digest a=1, password="FAKE\nFAKE" visible', 'Authorization: [REDACTED] visible'),
            ('password="FAKE https://u:FAKE@host FAKE" visible', 'password=[REDACTED] visible'),
            ('auth:\n  password: "FAKE one"\n  user: visible', 'auth:\n  password: [REDACTED]\n  user: visible'),
            ('auth:\n  db_password: FAKE\n  user: visible', 'auth:\n  [REDACTED]password: [REDACTED]\n  user: visible'),
            # The quote that closes a prompt or an empty header is not an opening quote.
            ('read -p "Password: " x; password="FAKE one" visible', 'read -p "Password: [REDACTED] visible'),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(session_masking.mask_secrets(raw), expected)

    def test_authorization_inside_escaped_json_stops_at_its_own_delimiter(self):
        text = 'curl -H "Authorization: Digest a=\\"FAKE\\", b=\\"FAKE\\"" https://visible'
        for depth in range(3):
            with self.subTest(depth=depth):
                masked = session_masking.mask_secrets(text)
                self.assertNotIn("FAKE", masked)
                self.assertIn("https://visible", masked)
            text = json.dumps({"command": text})

    def test_call_arguments_are_masked_once_as_decoded_strings_and_fields(self):
        arguments = {
            "command": "Authorization: Token FAKE\nX-Visible: yes\nCookie: a=FAKE\nHost: visible",
            "argv": ["-H", "Authorization: token FAKE", "visible"],
            "api_key": "FAKE", "token": {"nested": "FAKE"}, "password": 12345, "max_tokens": 7,
        }
        self.assertEqual(json.loads(session_masking.mask_json(json.dumps(arguments))), {
            "command": "Authorization: [REDACTED]\nX-Visible: yes\nCookie: [REDACTED]\nHost: visible",
            "argv": ["-H", "Authorization: [REDACTED]", "visible"],
            "api_key": "[REDACTED]", "token": "[REDACTED]", "password": "[REDACTED]", "max_tokens": 7,
        })

    def test_a_value_recorded_beside_its_secret_name_is_masked(self):
        headers = [["Authorization", "Token FAKE"], ["Proxy-Authorization", "ApiKey FAKE"], ["Cookie", "a=FAKE"],
                   ["Set-Cookie", "a=FAKE"], ["Accept", "visible"]]
        arguments = {
            "headers": headers,
            "extraHTTPHeaders": [{"name": "Authorization", "value": "Token FAKE"}, {"key": "Accept", "value": "visible"}],
            "fields": [{"name": "Password", "type": "textbox", "value": "FAKE"}, {"name": "City", "value": "visible"}],
            "allowed": [["Authorization", "visible"]],
            "names": ["Authorization", "visible"],
        }
        self.assertEqual(json.loads(session_masking.mask_json(json.dumps(arguments))), {
            "headers": [[name, "[REDACTED]"] for name, _ in headers[:4]] + [["Accept", "visible"]],
            "extraHTTPHeaders": [{"name": "Authorization", "value": "[REDACTED]"}, {"key": "Accept", "value": "visible"}],
            "fields": [{"name": "Password", "type": "textbox", "value": "[REDACTED]"}, {"name": "City", "value": "visible"}],
            "allowed": [["Authorization", "visible"]],
            "names": ["Authorization", "visible"],
        })
        cases = (
            ('{"name": "Cookie", "value": "a=FAKE"}, visible', '{"name": "Cookie", "value": [REDACTED]}, visible'),
            (r'{\"key\":\"DB_PASSWORD\",\"value\":\"FAKE\"}', r'{\"key\":\"DB_PASSWORD\",\"value\":[REDACTED]}'),
            ('{"name": "Accept", "value": "visible"}', '{"name": "Accept", "value": "visible"}'),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(session_masking.mask_secrets(raw), expected)

    def test_a_long_run_of_backslashes_takes_linear_time(self):
        # Linear work takes about 30 ms. A rule that restarts at every backslash takes seconds.
        started = time.perf_counter()
        session_masking.mask_secrets("\\" * 32768)
        self.assertLess(time.perf_counter() - started, 1)

    def test_command_options_and_common_keys_are_masked(self):
        cases = (
            ('mysql --password FAKE visible', 'mysql --password [REDACTED] visible'),
            ("x --db-password 'FAKE one' visible", 'x --db-password [REDACTED] visible'),
            ('x --no-auth --visible', 'x --no-auth --visible'),
            ('x --token\nvisible --max-tokens 10', 'x --token\nvisible --max-tokens 10'),
            ('curl -u user:FAKE https://visible', 'curl -u user:[REDACTED] https://visible'),
            ('curl --user "user:FAKE one" https://visible', 'curl --user "user:[REDACTED]" https://visible'),
            ('curl -u user:"FAKE" https://visible', 'curl -u user:[REDACTED] https://visible'),
            ("curl -u user:$'FAKE one' https://visible", 'curl -u user:[REDACTED] https://visible'),
            ('run("curl -u user:FAKE", "visible")', 'run("curl -u user:[REDACTED]", "visible")'),
            ('run("curl -u user:" + visible)', 'run("curl -u user:" + visible)'),
            ("x --password $'FAKE one' visible", 'x --password [REDACTED] visible'),
            (r'curl -u user:FAKE\$FAKE https://visible', 'curl -u user:[REDACTED] https://visible'),
            (r'curl -u "user:FAKE\"FAKE" https://visible', 'curl -u "user:[REDACTED]" https://visible'),
            (r'mysql --password FAKE\$FAKE\nvisible', r'mysql --password [REDACTED]\nvisible'),
            ('docker run -u 1000:1000 visible', 'docker run -u 1000:1000 visible'),
            ('git push -u origin a:b', 'git push -u origin a:b'),
            ('aws_secret_access_key = FAKE', 'aws_secret_access_key = [REDACTED]'),
            ('PRIVATE_KEY=FAKE visible', 'PRIVATE_KEY=[REDACTED] visible'),
            ('ghp_' + 'FAKE' * 9 + ' visible', '[REDACTED_KEY] visible'),
            ('github_pat_' + 'FAKE_' * 9 + ' visible', '[REDACTED_KEY] visible'),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(session_masking.mask_secrets(raw), expected)

    def test_private_key_url_credentials_and_boundary_secret_are_masked(self):
        raw = (
            "https://alice:correct-horse@example.test/path "
            "-----BEGIN TEST PRIVATE KEY-----private-material-----END TEST PRIVATE KEY----- "
            + "x" * 280
            + " token=BOUNDARY_SECRET_VALUE"
        )
        masked = excerpt(raw)
        self.assertNotIn("alice", masked)
        self.assertNotIn("correct-horse", masked)
        self.assertNotIn("private-material", masked)
        self.assertNotIn("BOUNDARY_SECRET_VALUE", masked)
        self.assertLessEqual(len(masked), session_masking.MAX_EVIDENCE_CHARS)

    def test_centered_evidence_handles_casefold_expansion_and_whitespace(self):
        raw = "ß" * 500 + " 한글\n\tStraße context " + "tail " * 100
        evidence = excerpt(raw, queries=("한글\nSTRASSE",))
        self.assertIn("한글 Straße context", evidence)
        self.assertLessEqual(len(evidence), session_masking.MAX_EVIDENCE_CHARS)

    def test_evidence_falls_back_to_masked_prefix_without_visible_query(self):
        raw = "prefix " * 100 + " token=SYNTHETIC_HIDDEN_VALUE " + "tail " * 100
        prefix = excerpt(raw)
        for queries in ((), ("SYNTHETIC_HIDDEN_VALUE",), ("tool-metadata-only",), ("",)):
            with self.subTest(queries=queries):
                self.assertEqual(excerpt(raw, queries=queries), prefix)
        self.assertEqual(prefix, raw[:299] + "…")

    def test_centered_evidence_masks_entire_source_before_selecting_window(self):
        secret = "SYNTHETIC_" + "x" * 800
        raw = "prefix " * 100 + " token=" + secret + " visible-target " + "tail " * 100
        evidence = excerpt(raw, queries=(secret, "visible-target"))
        self.assertIn("visible-target", evidence)
        self.assertIn("token=[REDACTED]", evidence)
        self.assertNotIn("SYNTHETIC_", evidence)
        self.assertNotIn("xxx", evidence)
        private_key = (
            "prefix " * 100 + "-----BEGIN TEST PRIVATE KEY-----" + "secret-material " * 100
            + "-----END TEST PRIVATE KEY----- visible-target " + "tail " * 100
        )
        evidence = excerpt(private_key, queries=("visible-target",))
        self.assertIn("[REDACTED_PRIVATE_KEY]", evidence)
        self.assertIn("visible-target", evidence)
        self.assertNotIn("secret-material", evidence)

    def test_centered_evidence_respects_limits_and_text_edges(self):
        for raw in ("needle " + "x" * 700, "x" * 700 + " needle", "short needle"):
            for limit in (0, 1, 2, 3, 20, 300):
                with self.subTest(raw=raw[:20], limit=limit):
                    evidence = excerpt(raw, limit, queries=("needle",))
                    self.assertLessEqual(len(evidence), limit)
                    if limit >= 20:
                        self.assertIn("needle", evidence)
                    if len(raw) <= limit:
                        self.assertEqual(evidence, raw)

    def test_excerpt_metadata_reports_shortening_within_limits(self):
        for limit in [-1, 0, 1, 2, 3, 10, 300]:
            for text in ["", "…", "needle " + "x" * 1000]:
                with self.subTest(limit=limit, text_length=len(text)):
                    evidence, truncated = session_masking.mask_and_shorten_with_metadata(text, limit, ("needle",))
                    self.assertLessEqual(len(evidence), max(0, limit))
                    self.assertEqual(truncated, len(text) > max(0, limit))


if __name__ == "__main__":
    unittest.main()
