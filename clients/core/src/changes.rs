//! Which part of the screen changed since the last captured frame, compared on
//! the pixels before JPEG. The brain judges a frame by this area (a blinking
//! caret is not "the click worked", a check mark a few pixels wide is), and an
//! unchanged screen is neither encoded nor sent again.

use crate::backend::Frame;
use crate::privacy::TargetBinding;

/// The last captured picture and the JPEG made from it.
struct Shot {
    size: [u32; 2],
    pixels: Vec<u8>,
    jpeg: Vec<u8>,
}

/// One per capture backend. Give it every frame, at the size that is sent.
#[derive(Default)]
pub struct Differ {
    last: Option<Shot>,
}

impl Differ {
    /// The frame for `pixels` (rows packed, 3 or 4 bytes a pixel). `encode`
    /// makes the JPEG and is not called when nothing changed: the last one
    /// shows exactly these pixels.
    pub fn frame(
        &mut self,
        size: [u32; 2],
        pixels: Vec<u8>,
        owner: Option<TargetBinding>,
        encode: impl FnOnce(&[u8]) -> Result<Vec<u8>, String>,
    ) -> Result<Frame, String> {
        let [width, height] = size;
        let same_size = |s: &&Shot| s.size == size && s.pixels.len() == pixels.len();
        let changed_rect = self
            .last
            .as_ref()
            .filter(same_size)
            .map(|s| changed_rect(&s.pixels, &pixels, size));
        let unchanged = changed_rect.as_ref().is_some_and(Vec::is_empty);
        let jpeg = if unchanged && let Some(s) = &self.last {
            s.jpeg.clone()
        } else {
            let jpeg = encode(&pixels)?;
            self.last = Some(Shot {
                size,
                pixels,
                jpeg: jpeg.clone(),
            });
            jpeg
        };
        Ok(Frame {
            jpeg,
            width,
            height,
            owner,
            changed_rect,
        })
    }
}

/// The smallest `[x, y, w, h]` that holds every pixel that differs; empty when
/// none does. Both pictures have `size` and the same layout.
pub fn changed_rect(a: &[u8], b: &[u8], size: [u32; 2]) -> Vec<i64> {
    let (w, h) = (size[0] as usize, size[1] as usize);
    if w == 0 || a.len() < h.max(1) {
        return Vec::new();
    }
    let row = a.len() / h;
    let bytes = (row / w).max(1);
    let mut found: Option<[usize; 4]> = None; // left, top, right, bottom (inclusive)
    for (y, (ra, rb)) in a.chunks_exact(row).zip(b.chunks_exact(row)).enumerate() {
        if ra == rb {
            continue;
        }
        let differs = |i: &usize| ra[*i] != rb[*i];
        let (Some(first), Some(last)) = ((0..row).find(differs), (0..row).rev().find(differs)) else {
            continue;
        };
        let (left, right) = (first / bytes, last / bytes);
        found = Some(match found {
            None => [left, y, right, y],
            Some([l, t, r, _]) => [l.min(left), t, r.max(right), y],
        });
    }
    found.map_or_else(Vec::new, |[l, t, r, b]| {
        [l, t, r - l + 1, b - t + 1].map(|v| v as i64).to_vec()
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn screen(lit: &[(usize, usize)], bytes: usize) -> Vec<u8> {
        let mut p = vec![0u8; 20 * 10 * bytes];
        for (x, y) in lit {
            p[(y * 20 + x) * bytes + 1] = 9;
        }
        p
    }

    #[test]
    fn the_area_is_the_smallest_box_around_every_changed_pixel() {
        for bytes in [3, 4] {
            let rect = |a: &[_], b: &[_]| changed_rect(&screen(a, bytes), &screen(b, bytes), [20, 10]);
            assert_eq!(rect(&[], &[]), Vec::<i64>::new());
            assert_eq!(rect(&[(3, 3)], &[(3, 3)]), Vec::<i64>::new());
            assert_eq!(rect(&[], &[(7, 4)]), [7, 4, 1, 1]);
            assert_eq!(rect(&[(0, 0)], &[(19, 9)]), [0, 0, 20, 10]);
            // A later row can reach further left than the first one.
            assert_eq!(rect(&[], &[(9, 2), (4, 5), (11, 3)]), [4, 2, 8, 4]);
        }
        assert_eq!(changed_rect(&[], &[], [0, 0]), Vec::<i64>::new());
    }

    #[test]
    fn an_unchanged_screen_is_not_encoded_again() {
        let mut d = Differ::default();
        let mut encoded = 0;
        let mut shot = |d: &mut Differ, lit: &[(usize, usize)], size| {
            let f = d.frame(size, screen(lit, 3), None, |p| {
                encoded += 1;
                Ok(vec![encoded, p.len() as u8])
            });
            let f = f.unwrap();
            (f.jpeg[0], f.changed_rect)
        };
        assert_eq!(shot(&mut d, &[], [20, 10]), (1, None), "nothing to compare with");
        assert_eq!(shot(&mut d, &[], [20, 10]), (1, Some(vec![])));
        assert_eq!(shot(&mut d, &[(2, 2)], [20, 10]), (2, Some(vec![2, 2, 1, 1])));
        assert_eq!(shot(&mut d, &[(2, 2)], [20, 10]), (2, Some(vec![])));
        // Another shape cannot be compared, even with as many pixels.
        assert_eq!(shot(&mut d, &[(2, 2)], [10, 20]), (3, None));
    }

    #[test]
    fn a_failed_encode_is_not_remembered() {
        let mut d = Differ::default();
        d.frame([20, 10], screen(&[], 3), None, |_| Ok(vec![1])).unwrap();
        assert!(
            d.frame([20, 10], screen(&[(1, 1)], 3), None, |_| Err("jpeg".into()))
                .is_err()
        );
        // The change was never sent, so it still counts next time.
        let f = d.frame([20, 10], screen(&[(1, 1)], 3), None, |_| Ok(vec![2])).unwrap();
        assert_eq!((f.jpeg, f.changed_rect), (vec![2], Some(vec![1, 1, 1, 1])));
    }
}
