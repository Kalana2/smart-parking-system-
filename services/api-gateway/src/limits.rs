//! How often one key may do something: at most `max` times in each of its own minutes.

use std::{
    collections::HashMap,
    hash::Hash,
    sync::{Mutex, PoisonError},
    time::{Duration, Instant},
};

const WINDOW: Duration = Duration::from_secs(60);
const MAX_KEYS: usize = 10_000;

pub struct Limiter<K> {
    max: u32,
    seen: Mutex<HashMap<K, (Instant, u32)>>,
}

impl<K: Hash + Eq> Limiter<K> {
    pub fn new(max: u32) -> Self {
        Self { max, seen: Mutex::default() }
    }

    /// Counts one use. An error says how long to wait.
    pub fn take(&self, key: K, now: Instant) -> Result<(), Duration> {
        let mut seen = self.seen.lock().unwrap_or_else(PoisonError::into_inner);
        if seen.len() >= MAX_KEYS && !seen.contains_key(&key) {
            seen.retain(|_, (since, _)| now.duration_since(*since) < WINDOW);
            if seen.len() >= MAX_KEYS {
                return Err(WINDOW); // a flood from many addresses: bounded memory comes first
            }
        }
        let (since, count) = seen.entry(key).or_insert((now, 0));
        if now.duration_since(*since) >= WINDOW {
            (*since, *count) = (now, 0);
        }
        if *count >= self.max {
            return Err(WINDOW - now.duration_since(*since));
        }
        *count += 1;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_key_has_its_own_minute() {
        let (limiter, start) = (Limiter::new(2), Instant::now());
        let after = |seconds| start + Duration::from_secs(seconds);
        assert!(limiter.take("a", start).is_ok());
        assert!(limiter.take("a", after(10)).is_ok());
        assert_eq!(limiter.take("a", after(20)), Err(Duration::from_secs(40)));
        assert!(limiter.take("b", after(20)).is_ok());
        assert!(limiter.take("a", after(60)).is_ok());
    }

    #[test]
    fn memory_is_bounded_and_freed() {
        let (limiter, start) = (Limiter::new(1), Instant::now());
        for key in 0..MAX_KEYS {
            assert!(limiter.take(key, start).is_ok());
        }
        assert!(limiter.take(MAX_KEYS, start).is_err());
        assert!(limiter.take(MAX_KEYS, start + WINDOW).is_ok());
        assert_eq!(limiter.seen.lock().unwrap().len(), 1);
    }
}
