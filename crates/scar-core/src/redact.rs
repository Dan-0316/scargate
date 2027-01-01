//! Redact before persisting text. Matching and path resolution need the original input.

use std::sync::LazyLock;

use regex::Regex;

static PRIVATE_KEY: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?s)-----BEGIN (?:[A-Z0-9-]+ )*PRIVATE KEY-----.*?(?:-----END (?:[A-Z0-9-]+ )*PRIVATE KEY-----|\z)").unwrap()
});

static CREDENTIAL: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(concat!(
        r"(?x)",
        r"\b(?:A(?:KIA|SIA)[A-Z0-9]{16}",
        r"|(?:gh[pousr]_|github_pat_|sk-|[spr]k_(?:live|test)_|xox[baprs]-|pypi-|hf_)[a-zA-Z0-9_.-]{8,}=*",
        r"|eyJ[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+)",
        r"|(?P<auth>(?i:\bBearer|\bBasic)[\t\x20]+)[a-zA-Z0-9._~+/-]+=*",
        r#"|(?P<url>\b[a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s:@"']+:[^/\s"']*@"#,
    )).unwrap()
});

static ASSIGNMENT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(concat!(
        r#"(?ix)(\b(?:[a-z0-9_-]+[_-])?(?:password|secret(?:_access)?_key|secret|token|api[_-]?key)\b["']?[\t\x20]*[:=][\t\x20]*)"#,
        r#"(?: "(?:\\.|[^"\\])*(?:"|\\?\z) | '(?:\\.|[^'\\])*(?:'|\\?\z) | [^\s,;&"']+ )"#,
    )).unwrap()
});

static HOME: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(concat!(
        r#"(?i)(?:(?:[a-z]:|/mnt/[a-z])?[/\\]+users|[/\\]+home)[/\\]+[^/\\\s"'<>:,;]+"#,
        r#"(?:[ ][^/\\\r\n"'<>:,;@=]+(?P<sep>[/\\"']))?|/root\b"#,
    ))
    .unwrap()
});

pub fn redact(text: &str) -> String {
    let text = PRIVATE_KEY.replace_all(text, "[REDACTED]");
    let text = CREDENTIAL.replace_all(&text, |caps: &regex::Captures<'_>| {
        if let Some(scheme) = caps.name("url") {
            format!("{}[REDACTED]@", scheme.as_str())
        } else if let Some(auth) = caps.name("auth") {
            format!("{}[REDACTED]", auth.as_str())
        } else {
            "[REDACTED]".into()
        }
    });
    let text = ASSIGNMENT.replace_all(&text, "$1[REDACTED]");
    HOME.replace_all(&text, "~$sep").into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn provider_tokens_and_jwts_are_removed_in_full() {
        for token in [
            "AKIA0123456789ABCDEF",
            "ghp_1234567890",
            "gho_1234567890",
            "ghu_1234567890",
            "ghs_1234567890",
            "ghr_1234567890",
            "github_pat_fake_example",
            "sk-proj-fake_test_1234",
            "sk-ant-api03-test_0000-0000",
            "sk_live_0123456789",
            "rk_test_0123456789",
            "xoxb-1234-5678-test",
            "pypi-AgEIcHlwaS5vcmc",
            "hf_0123abcDEF",
            "eyJhbGciOiJI.eyJzdWIiOiIx.ABC_X-1",
        ] {
            assert_eq!(redact(token), "[REDACTED]", "{token}");
        }
    }

    #[test]
    fn private_keys_cover_multiple_lines_and_incomplete_logs() {
        let keys = "a -----BEGIN RSA PRIVATE KEY-----\r\nkey1\n-----END RSA PRIVATE KEY----- b \
                    -----BEGIN OPENSSH PRIVATE KEY-----\nkey2";
        assert_eq!(redact(keys), "a [REDACTED] b [REDACTED]");
    }

    #[test]
    fn auth_schemes_keep_context_and_ssh_remotes() {
        assert_eq!(
            redact("Bearer a+/b== Basic z/8+= postgres://u:p%40s@host:12/db https://me:pw@site git@github.com:org/repo"),
            "Bearer [REDACTED] Basic [REDACTED] postgres://[REDACTED]@host:12/db https://[REDACTED]@site git@github.com:org/repo"
        );
    }

    #[test]
    fn assignments_include_quoted_spaces_and_escaped_quotes() {
        let text =
            r#"DB_PASSWORD="two \"words\" here" SECRET='a b' token=a+b/c== "API_KEY": "c d" ok"#;
        assert_eq!(
            redact(text),
            r#"DB_PASSWORD=[REDACTED] SECRET=[REDACTED] token=[REDACTED] "API_KEY": [REDACTED] ok"#
        );
    }

    #[test]
    fn partial_logs_and_home_names_with_spaces_do_not_leak_tails() {
        assert_eq!(redact("PASSWORD=\"first last"), "PASSWORD=[REDACTED]");
        assert_eq!(
            redact(r#""C:\Users\Jane Doe\repo" git@github.com:org/repo"#),
            r#""~\repo" git@github.com:org/repo"#
        );
        assert_eq!(redact(r"C:\\Users\\Jane\\repo"), r"~\\repo");
    }

    #[test]
    fn home_prefixes_leave_relative_context() {
        assert_eq!(
            redact(
                r"C:\Users\Jane\repo D:/Users/Jo/x /home/élève/.env /mnt/c/Users/me/a /Users/dev/b /root/.ssh"
            ),
            r"~\repo ~/x ~/.env ~/a ~/b ~/.ssh"
        );
    }
}
