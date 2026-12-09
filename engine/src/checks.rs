use regex::Regex;
use serde::Deserialize;

use crate::data::{Data, Literal};

/// What a value must satisfy, from `Length`, `Range`, `Pattern` and `Email` in the Python type hint.
#[derive(Clone, Debug, Default, Deserialize, PartialEq)]
pub struct Check {
    #[serde(default)]
    pub min_length: Option<usize>,
    #[serde(default)]
    pub max_length: Option<usize>,
    #[serde(default)]
    pub min: Option<Literal>,
    #[serde(default)]
    pub max: Option<Literal>,
    #[serde(default)]
    pub pattern: Option<String>,
    #[serde(default)]
    pub email: bool,
}

pub struct Checker {
    check: Check,
    pattern: Option<Regex>,
}

impl Checker {
    pub fn new(check: Check) -> Result<Self, String> {
        for bound in [&check.min, &check.max].into_iter().flatten() {
            if !matches!(bound, Literal::Int(_) | Literal::Float(_)) {
                return Err("a range needs numbers".to_string());
            }
        }
        let pattern = check
            .pattern
            .as_deref()
            .map(|pattern| {
                Regex::new(pattern).map_err(|error| format!("invalid pattern {pattern:?}: {error}"))
            })
            .transpose()?;
        Ok(Checker { check, pattern })
    }

    pub fn check(&self, value: &Data) -> Result<(), String> {
        match value {
            Data::Text(text) => {
                self.length(text.chars().count(), "length must be", "")?;
                if let Some(pattern) = &self.pattern
                    && !pattern.is_match(text)
                {
                    return Err(format!("must match {}", pattern.as_str()));
                }
                if self.check.email && !is_email(text) {
                    return Err("not a valid email".to_string());
                }
                Ok(())
            }
            Data::List(items) => self.length(items.len(), "must have", " items"),
            Data::Int(_) | Data::Float(_) => self.range(value),
            _ => Ok(()),
        }
    }

    fn length(&self, length: usize, subject: &str, unit: &str) -> Result<(), String> {
        let (min, max) = (self.check.min_length, self.check.max_length);
        if min.is_some_and(|min| length < min) || max.is_some_and(|max| length > max) {
            return Err(match (min, max) {
                (Some(min), Some(max)) => format!("{subject} {min} to {max}{unit}"),
                (Some(min), None) => format!("{subject} at least {min}{unit}"),
                (None, Some(max)) => format!("{subject} at most {max}{unit}"),
                (None, None) => unreachable!("a length is out of bounds"),
            });
        }
        Ok(())
    }

    fn range(&self, value: &Data) -> Result<(), String> {
        if let Some(min) = &self.check.min
            && compare(value, min) == Some(std::cmp::Ordering::Less)
        {
            return Err(format!("must be at least {}", show(min)));
        }
        if let Some(max) = &self.check.max
            && compare(value, max) == Some(std::cmp::Ordering::Greater)
        {
            return Err(format!("must be at most {}", show(max)));
        }
        Ok(())
    }
}

fn compare(value: &Data, bound: &Literal) -> Option<std::cmp::Ordering> {
    match (value, bound) {
        (Data::Int(value), Literal::Int(bound)) => Some(value.cmp(bound)),
        (Data::Int(value), Literal::Float(bound)) => (*value as f64).partial_cmp(bound),
        (Data::Float(value), Literal::Int(bound)) => value.partial_cmp(&(*bound as f64)),
        (Data::Float(value), Literal::Float(bound)) => value.partial_cmp(bound),
        _ => None,
    }
}

fn show(bound: &Literal) -> String {
    match bound {
        Literal::Int(bound) => bound.to_string(),
        Literal::Float(bound) => bound.to_string(),
        _ => String::new(),
    }
}

/// One `@`, a local part and a domain of labels with a dot, no spaces. Not the full RFC 5322.
fn is_email(text: &str) -> bool {
    let Some((local, domain)) = text.rsplit_once('@') else {
        return false;
    };
    let is_label = |label: &str| {
        !label.is_empty()
            && !label.starts_with('-')
            && !label.ends_with('-')
            && label.chars().all(|c| c.is_alphanumeric() || c == '-')
    };
    text.len() <= 254
        && !local.is_empty()
        && local.len() <= 64
        && !local.contains(char::is_whitespace)
        && !local.contains('@')
        && domain.contains('.')
        && domain.split('.').all(is_label)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn checker(json: &str) -> Checker {
        Checker::new(serde_json::from_str(json).unwrap()).unwrap()
    }

    #[test]
    fn length_counts_characters_and_items() {
        let check = checker(r#"{"min_length": 1, "max_length": 3}"#);
        assert!(check.check(&Data::Text("éé")).is_ok());
        assert_eq!(
            check.check(&Data::Text("")),
            Err("length must be 1 to 3".to_string())
        );
        assert_eq!(
            check.check(&Data::Text("abcd")),
            Err("length must be 1 to 3".to_string())
        );
        let items = [Data::Null; 4];
        assert_eq!(
            check.check(&Data::List(&items)),
            Err("must have 1 to 3 items".to_string())
        );
    }

    #[test]
    fn range_mixes_ints_and_floats() {
        let check = checker(r#"{"min": 1, "max": 2.5}"#);
        assert!(check.check(&Data::Int(2)).is_ok());
        assert_eq!(
            check.check(&Data::Int(0)),
            Err("must be at least 1".to_string())
        );
        assert_eq!(
            check.check(&Data::Float(2.6)),
            Err("must be at most 2.5".to_string())
        );
        assert!(check.check(&Data::Null).is_ok());
    }

    #[test]
    fn pattern_and_email() {
        let check = checker(r#"{"pattern": "^[a-z]+$", "email": true}"#);
        assert_eq!(
            check.check(&Data::Text("A@b.co")),
            Err("must match ^[a-z]+$".to_string())
        );
        let email = checker(r#"{"email": true}"#);
        for good in ["a@b.co", "a.b+c@sub.example.org"] {
            assert!(email.check(&Data::Text(good)).is_ok(), "{good}");
        }
        for bad in [
            "", "a", "a@b", "@b.co", "a b@c.de", "a@@b.co", "a@-b.co", "a@b..co",
        ] {
            assert!(email.check(&Data::Text(bad)).is_err(), "{bad}");
        }
    }

    #[test]
    fn bad_patterns_and_bounds_are_refused() {
        let invalid = |json| Checker::new(serde_json::from_str(json).unwrap());
        assert!(invalid(r#"{"pattern": "("}"#).is_err());
        assert!(invalid(r#"{"min": "a"}"#).is_err());
    }
}
