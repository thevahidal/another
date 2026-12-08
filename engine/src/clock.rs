use std::cell::Cell;
use std::time::{SystemTime, UNIX_EPOCH};

pub type Date = [u8; 29];

/// Formats the `date` header at most once per second.
pub struct Clock {
    second: Cell<u64>,
    date: Cell<Date>,
}

impl Clock {
    pub fn new() -> Self {
        Clock {
            second: Cell::new(u64::MAX),
            date: Cell::new([0; 29]),
        }
    }

    pub fn date(&self) -> Date {
        let now = SystemTime::now();
        let second = now
            .duration_since(UNIX_EPOCH)
            .map_or(0, |elapsed| elapsed.as_secs());
        if second != self.second.get() {
            let mut date = [0; 29];
            date.copy_from_slice(httpdate::fmt_http_date(now).as_bytes());
            self.date.set(date);
            self.second.set(second);
        }
        self.date.get()
    }
}
