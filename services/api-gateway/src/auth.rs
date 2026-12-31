//! Passwords and tokens.

use std::sync::LazyLock;

use argon2::{
    Argon2,
    password_hash::{PasswordHasher, PasswordVerifier, phc::PasswordHash},
};
use base64::{Engine, prelude::BASE64_URL_SAFE_NO_PAD as BASE64};
use hmac::{Hmac, KeyInit, Mac};
use serde::{Deserialize, Serialize};
use sha2::Sha256;

pub const MIN_PASSWORD: usize = 12;
pub const MAX_PASSWORD: usize = 128;

/// The only header given out or accepted, {"alg":"HS256","typ":"JWT"}: a token cannot choose how it is checked.
const HEADER: &str = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Role {
    Admin,
    Viewer,
}

impl Role {
    pub fn parse(text: &str) -> Option<Self> {
        match text {
            "admin" => Some(Self::Admin),
            "viewer" => Some(Self::Viewer),
            _ => None,
        }
    }

    pub fn name(self) -> &'static str {
        match self {
            Self::Admin => "admin",
            Self::Viewer => "viewer",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Claims {
    /// The account id. A string, as the JWT standard asks.
    pub sub: String,
    pub role: Role,
    /// Unix seconds.
    pub exp: u64,
}

pub struct Tokens(Hmac<Sha256>);

impl Tokens {
    pub fn new(secret: &str) -> Self {
        Self(Hmac::new_from_slice(secret.as_bytes()).expect("HMAC takes a key of any length"))
    }

    pub fn issue(&self, claims: &Claims) -> String {
        let body = serde_json::to_vec(claims).expect("claims are plain text and numbers");
        let signed = format!("{HEADER}.{}", BASE64.encode(body));
        let signature = self.0.clone().chain_update(&signed).finalize().into_bytes();
        format!("{signed}.{}", BASE64.encode(signature))
    }

    pub fn check(&self, token: &str, now: u64) -> Option<Claims> {
        let (signed, signature) = token.rsplit_once('.')?;
        // verify_slice takes the same time wherever the difference is.
        self.0.clone().chain_update(signed).verify_slice(&BASE64.decode(signature).ok()?).ok()?;
        let body = signed.strip_prefix(HEADER)?.strip_prefix('.')?;
        let claims: Claims = serde_json::from_slice(&BASE64.decode(body).ok()?).ok()?;
        (now < claims.exp).then_some(claims)
    }
}

/// Slow on purpose (tens of milliseconds and 19 MB): not for an async task.
pub fn hash_password(password: &str) -> Result<String, argon2::password_hash::Error> {
    Ok(Argon2::default().hash_password(password.as_bytes())?.to_string())
}

/// Without an account it still does the work, so the time does not tell which emails exist. As slow as `hash_password`.
pub fn password_matches(password: &str, hash: Option<&str>) -> bool {
    static NOBODY: LazyLock<String> = LazyLock::new(|| hash_password("nobody has this password").expect("the system has randomness"));
    let right = PasswordHash::new(hash.unwrap_or(&NOBODY))
        .is_ok_and(|parsed| Argon2::default().verify_password(password.as_bytes(), &parsed).is_ok());
    right && hash.is_some()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn claims() -> Claims {
        Claims { sub: "7".into(), role: Role::Viewer, exp: 1000 }
    }

    #[test]
    fn a_token_is_good_until_it_expires() {
        let tokens = Tokens::new("key");
        let token = tokens.issue(&claims());
        assert_eq!(tokens.check(&token, 999), Some(claims()));
        assert_eq!(tokens.check(&token, 1000), None);
        assert_eq!(Tokens::new("other").check(&token, 0), None);
    }

    #[test]
    fn the_header_is_the_standard_one() {
        assert_eq!(BASE64.decode(HEADER).unwrap(), br#"{"alg":"HS256","typ":"JWT"}"#);
    }

    #[test]
    fn a_changed_token_is_refused() {
        let tokens = Tokens::new("key");
        let token = tokens.issue(&claims());
        let parts: Vec<&str> = token.split('.').collect();
        let admin = BASE64.encode(br#"{"sub":"7","role":"admin","exp":1000}"#);
        let none = BASE64.encode(br#"{"alg":"none","typ":"JWT"}"#);
        for bad in [
            format!("{}.{admin}.{}", parts[0], parts[2]),
            format!("{none}.{}.", parts[1]),
            format!("{none}.{}.{}", parts[1], parts[2]),
            format!("{}.{}.", parts[0], parts[1]),
            format!("{}.{}", parts[0], parts[1]),
            format!("{token}A"),
            format!("{token}.x"),
            String::new(),
            "..".into(),
        ] {
            assert_eq!(tokens.check(&bad, 0), None, "{bad}");
        }
    }

    #[test]
    fn a_good_signature_under_another_header_is_refused() {
        let tokens = Tokens::new("key");
        let signed = format!("{}.{}", BASE64.encode(br#"{"alg":"HS512"}"#), BASE64.encode(serde_json::to_vec(&claims()).unwrap()));
        let signature = BASE64.encode(tokens.0.clone().chain_update(&signed).finalize().into_bytes());
        assert_eq!(tokens.check(&format!("{signed}.{signature}"), 0), None);
    }

    #[test]
    fn a_password_matches_only_its_own_hash() {
        let hash = hash_password("correct horse battery").unwrap();
        assert!(hash.starts_with("$argon2id$") && hash.len() <= 100, "{hash}");
        assert!(password_matches("correct horse battery", Some(&hash)));
        assert!(!password_matches("correct horse batterz", Some(&hash)));
        assert!(!password_matches("nobody has this password", None));
        assert!(!password_matches("x", Some("not a hash")));
    }
}
