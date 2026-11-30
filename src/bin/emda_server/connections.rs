use crate::project::Permit;
use parking_lot::{Condvar, Mutex};
use std::collections::VecDeque;
use std::net::TcpStream;
use std::time::{Duration, Instant};

const MAX_IDLE_HANDLERS: usize = 4;
const IDLE_TIMEOUT: Duration = Duration::from_millis(250);

pub(super) struct Connection {
    pub(super) socket: TcpStream,
    pub(super) deadline: Instant,
    pub(super) permit: Permit,
}

#[derive(Default)]
struct State {
    queue: VecDeque<Connection>,
    waiting: usize,
    stopping: bool,
}

#[derive(Default)]
pub(super) struct Handlers {
    state: Mutex<State>,
    ready: Condvar,
}

impl Handlers {
    // Every queued connection already holds its admission permit and has a
    // waiting handler assigned. There is no additional backlog to drain.
    pub(super) fn dispatch(&self, connection: Connection) -> Option<Connection> {
        let mut state = self.state.lock();
        if state.waiting == state.queue.len() {
            return Some(connection);
        }
        state.queue.push_back(connection);
        self.ready.notify_one();
        None
    }

    pub(super) fn next(&self, permit: Permit) -> Option<Connection> {
        let mut state = self.state.lock();
        // Advertise an idle handler and release its previous slot under the
        // same lock the acceptor uses to dispatch its next connection.
        drop(permit);
        if state.stopping || state.waiting >= MAX_IDLE_HANDLERS {
            return None;
        }
        state.waiting += 1;
        let deadline = Instant::now() + IDLE_TIMEOUT;
        let next = loop {
            if let Some(connection) = state.queue.pop_front() {
                break Some(connection);
            }
            if state.stopping || Instant::now() >= deadline {
                break None;
            }
            self.ready.wait_until(&mut state, deadline);
        };
        state.waiting -= 1;
        next
    }

    pub(super) fn stop(&self) {
        self.state.lock().stopping = true;
        self.ready.notify_all();
    }

    pub(super) fn is_stopping(&self) -> bool {
        self.state.lock().stopping
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::project::Admission;
    use std::net::TcpListener;
    use std::sync::Arc;

    fn wait_for_idle(handlers: &Handlers) {
        let deadline = Instant::now() + Duration::from_secs(2);
        while handlers.state.lock().waiting == 0 {
            assert!(Instant::now() < deadline);
            std::thread::yield_now();
        }
    }

    #[test]
    fn already_admitted_connection_reuses_handler_and_stop_releases_idle_wait() {
        let handlers = Handlers::default();
        let admission = Arc::new(Admission::new(1));
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let _peer = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let (socket, peer) = listener.accept().unwrap();
        std::thread::scope(|scope| {
            let first = admission.enter().unwrap();
            scope.spawn(|| {
                let connection = handlers.next(first).expect("assigned connection");
                assert_eq!(connection.socket.peer_addr().unwrap(), peer);
                assert!(handlers.next(connection.permit).is_none());
            });
            wait_for_idle(&handlers);
            assert!(
                handlers
                    .dispatch(Connection {
                        socket,
                        deadline: Instant::now() + Duration::from_secs(1),
                        permit: admission.enter().unwrap(),
                    })
                    .is_none()
            );
            handlers.stop();
        });
        assert!(admission.is_idle());
    }

    #[test]
    fn idle_handler_expires_without_retaining_admission() {
        let handlers = Handlers::default();
        let admission = Arc::new(Admission::new(1));
        let started = Instant::now();
        let permit = admission.enter().unwrap();
        assert!(handlers.next(permit).is_none());
        assert!(started.elapsed() >= IDLE_TIMEOUT);
        assert!(admission.is_idle());
    }
}
