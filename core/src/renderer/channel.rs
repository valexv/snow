use std::cell::{Cell, RefCell};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Instant;

use anyhow::Result;

use super::{DisplayBuffer, FRAME_QUEUE_LEN, FrameReceiver};

thread_local! {
    /// Whether the frames rendered on this thread are held until released, rather than
    /// handed to the frontend as they are made
    static HOLDING: Cell<bool> = const { Cell::new(false) };

    /// Frames held, each with where it goes
    static HELD: RefCell<Vec<(FrameReceiver, DisplayBuffer)>> = const { RefCell::new(Vec::new()) };
}

/// Whether a frame is held. Read after each instruction, so it's a plain flag rather than
/// a thread local, which costs more to reach. With several emulators in one process, as in
/// tests, a frame held by one only ends the runs of instructions of the others early.
static ANY_HELD: AtomicBool = AtomicBool::new(false);

/// Holds the frames rendered on this thread from now on, until [`release_frames`].
///
/// A frame is due on screen when the machine's time reaches it. The emulator runs ahead of
/// the host's clock between the pacer's sleeps, so a frame handed over as it is made would
/// reach the frontend early, by however far ahead the machine was then. The emulator ends a
/// run of instructions on a held frame, sleeps until it is due and then releases it.
pub fn hold_frames() {
    HOLDING.set(true);
}

/// Hands the held frames to the frontend, and stops holding them. They're stamped as due
/// at `due`, or now.
pub fn release_frames(due: Option<Instant>) {
    HOLDING.set(false);
    ANY_HELD.store(false, Ordering::Relaxed);
    for (channel, mut buffer) in HELD.take() {
        buffer.due = Some(due.unwrap_or_else(Instant::now));
        hand_over(&channel, buffer);
    }
}

/// Gives the frontend a frame, past the oldest one waiting if there's no room
fn hand_over(channel: &FrameReceiver, buffer: DisplayBuffer) {
    crate::judder_log::log("gframe", buffer.seq as i64, 0, 0);
    let dropped = {
        let mut queue = channel.lock().unwrap();
        queue.push_back(buffer);
        (queue.len() > FRAME_QUEUE_LEN).then(|| queue.pop_front())
    };
    // Freed after the lock is let go
    drop(dropped);
}

/// Whether a frame is held on this thread
pub fn frame_held() -> bool {
    ANY_HELD.load(Ordering::Relaxed)
}

/// A renderer that feeds it display buffer back over a channel.
pub struct ChannelRenderer {
    displaybuffer: DisplayBuffer,
    channel: FrameReceiver,
}

impl Default for ChannelRenderer {
    fn default() -> Self {
        Self {
            displaybuffer: DisplayBuffer::new(0usize, 0usize),
            channel: Default::default(),
        }
    }
}

impl ChannelRenderer {
    pub fn get_receiver(&self) -> FrameReceiver {
        self.channel.clone()
    }

    /// Gets a reference to the back buffer
    pub fn buffer_mut(&mut self) -> &mut DisplayBuffer {
        &mut self.displaybuffer
    }

    /// False while the frontend has as many frames waiting as it takes, so that
    /// rendering a new one can be skipped
    pub fn frame_wanted(&self) -> bool {
        let held = HELD.with_borrow(|held| {
            held.iter()
                .filter(|(c, _)| Arc::ptr_eq(c, &self.channel))
                .count()
        });
        let wanted = self.channel.lock().unwrap().len() + held < FRAME_QUEUE_LEN;
        if !wanted {
            crate::judder_log::log("gskip", 0, 0, 0);
        }
        wanted
    }

    /// Renders changes to screen
    pub fn update(&mut self) -> Result<()> {
        let new_buffer = self.displaybuffer.new_from_this();
        let mut buffer = std::mem::replace(&mut self.displaybuffer, new_buffer);
        buffer.seq = crate::judder_log::frame_rendered();
        if HOLDING.get() {
            HELD.with_borrow_mut(|held| held.push((self.channel.clone(), buffer)));
            ANY_HELD.store(true, Ordering::Relaxed);
        } else {
            buffer.due = Some(Instant::now());
            hand_over(&self.channel, buffer);
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn holds_frames_until_released() {
        let mut renderer = ChannelRenderer::default();
        let frames = renderer.get_receiver();

        hold_frames();
        renderer.update().unwrap();
        assert!(frame_held());
        assert!(frames.lock().unwrap().is_empty());
        // One frame held leaves room for another
        assert!(renderer.frame_wanted());
        renderer.update().unwrap();
        assert!(!renderer.frame_wanted());

        release_frames(None);
        assert!(!frame_held());
        assert_eq!(frames.lock().unwrap().len(), 2);

        // Not holding: a frame is handed over as it is made, past the oldest
        renderer.update().unwrap();
        let queue = frames.lock().unwrap();
        assert_eq!(queue.len(), FRAME_QUEUE_LEN);
        assert!(queue[0].seq() < queue[1].seq());
    }
}
