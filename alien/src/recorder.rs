//! The flight recorder: a histogram for each stage a line goes through.

const BUCKETS: usize = 64 * 16;

#[derive(Clone)]
pub struct Histogram {
    counts: Box<[u32; BUCKETS]>,
    total: u64,
}

impl Default for Histogram {
    fn default() -> Histogram {
        Histogram { counts: Box::new([0; BUCKETS]), total: 0 }
    }
}

/// Sixteen buckets for each power of two: a value is off by at most 6 %.
fn bucket(value: u64) -> usize {
    if value < 16 {
        return value as usize;
    }
    let power = 63 - value.leading_zeros() as u64;
    ((power - 3) * 16 + ((value >> (power - 4)) & 15)) as usize
}

fn upper(bucket: usize) -> u64 {
    if bucket < 16 {
        return bucket as u64;
    }
    let (power, part) = (bucket as u64 / 16 + 3, bucket as u64 % 16);
    ((16 + part + 1) << (power - 4)) - 1
}

impl Histogram {
    pub fn add(&mut self, nanoseconds: u64) {
        let at = bucket(nanoseconds).min(BUCKETS - 1);
        self.counts[at] = self.counts[at].saturating_add(1);
        self.total += 1;
    }

    pub fn count(&self) -> u64 {
        self.total
    }

    /// The value below which `share` of them lie, in nanoseconds.
    pub fn quantile(&self, share: f64) -> u64 {
        let wanted = ((self.total as f64 * share).ceil() as u64).max(1);
        let mut seen = 0;
        for (at, &count) in self.counts.iter().enumerate() {
            seen += count as u64;
            if seen >= wanted {
                return upper(at);
            }
        }
        0
    }

    pub fn report(&self, stage: &str) -> String {
        let us = |share| self.quantile(share) as f64 / 1000.0;
        format!(
            "{stage}: {} lines, median {:.1} us, 99th {:.1} us, 99.9th {:.1} us",
            self.total,
            us(0.5),
            us(0.99),
            us(0.999)
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quantiles() {
        let mut h = Histogram::default();
        for value in 1..=1000u64 {
            h.add(value * 1000);
        }
        let median = h.quantile(0.5);
        assert!((500_000..=532_000).contains(&median), "{median}");
        assert!((990_000..=1_056_000).contains(&h.quantile(0.99)));
        for value in [0, 1, 15, 16, 17, 31, 32, 1 << 40, u64::MAX >> 1] {
            assert!(upper(bucket(value)) >= value);
        }
    }
}
