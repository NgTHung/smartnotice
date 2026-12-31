"""Run the extraction model in supervised processes that a timeout can stop."""

import json
import logging
import multiprocessing
import signal
from collections.abc import Callable
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from queue import Empty, Queue
from threading import Event, Lock, Thread
from time import monotonic

from smartnotice.schemas import Annotation, Notice

from .errors import (
    Busy,
    ExtractionTimeout,
    InvalidInput,
    ModelInvalidOutput,
    ModelUnavailable,
    NoEvents,
    TrackerError,
    origin,
)
from .extraction import Extractor, extract_demo, run_extractor

EXTRACTION_SECONDS = 120
START_SECONDS = 300  # Importing a model library and loading weights can take minutes.
IDLE_WAIT_SECONDS = 5
MAX_RESTART_DELAY = 60
READY = b"ready"
REPORTED = {
    error.code: error for error in (InvalidInput, NoEvents, ModelInvalidOutput, ModelUnavailable)
}
logger = logging.getLogger(__name__)


def load_demo_extractor() -> Extractor:
    """Return the parser of the demo format, which needs no model files."""
    return extract_demo


def _serve(load: Callable[[], Extractor], connection: Connection) -> None:
    """Load the model and answer notices until the service closes its end."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # The service stops its processes itself.
    extract = load()
    connection.send_bytes(READY)
    while True:
        try:
            notice = Notice.model_validate_json(connection.recv_bytes())
        except EOFError:
            return
        try:
            answer = {"annotation": run_extractor(extract, notice).model_dump(mode="json")}
        except TrackerError as exc:
            where = origin(exc.__cause__ or exc)
            answer = {"code": exc.code, "detail": str(exc), "location": where}
        connection.send_bytes(json.dumps(answer).encode())


class _Model:
    """Hold one model process and the service's end of its connection."""

    def __init__(self, process: BaseProcess, connection: Connection) -> None:
        self.process = process
        self.connection = connection

    def receive(self, seconds: float) -> bytes:
        """Return the next message, or raise TimeoutError, EOFError or OSError."""
        if not self.connection.poll(seconds):
            raise TimeoutError
        return self.connection.recv_bytes()

    def ask(self, notice: Notice, seconds: float) -> dict:
        self.connection.send_bytes(notice.model_dump_json().encode())
        return json.loads(self.receive(seconds))

    def kill(self) -> None:
        self.process.kill()
        self.process.join(5)


class ModelProcesses:
    """Extract notices in `count` processes, each with its own copy of the model.

    `load` runs once in every process and returns the extractor. It must be a function
    that Python can import by name, because the processes start fresh. A process that
    exceeds `timeout` seconds for a notice, or that ends, is killed and replaced. The
    other processes and the service continue meanwhile.
    """

    def __init__(
        self,
        load: Callable[[], Extractor] = load_demo_extractor,
        *,
        count: int = 2,
        timeout: float = EXTRACTION_SECONDS,
        start_timeout: float = START_SECONDS,
    ) -> None:
        self.load = load
        self.count = count
        self.timeout = timeout
        self.start_timeout = start_timeout
        # Spawned processes share no locks or database connections with the service.
        self._context = multiprocessing.get_context("spawn")
        self._idle: Queue[_Model] = Queue()
        self._models: set[_Model] = set()
        self._guard = Lock()  # Protects _models and the start of a process against stop.
        self._stopped = Event()
        self._started = False

    def start(self) -> None:
        """Start all processes without waiting for them. Call once."""
        if self._started:
            raise RuntimeError("Model processes can start only once")
        self._started = True
        for _ in range(self.count):
            self._launch()

    def stop(self) -> None:
        """Kill all processes. A running extraction ends with ModelUnavailable."""
        with self._guard:
            self._stopped.set()
            models = list(self._models)
        for model in models:
            model.kill()

    def extract(self, notice: Notice) -> Annotation:
        """Return the annotation of one notice from the next free process.

        Raise Busy when none becomes free within IDLE_WAIT_SECONDS, ExtractionTimeout
        after `timeout` seconds and ModelUnavailable when the process ends. Failures of
        the extractor arrive as the error that `run_extractor` raised in the process.
        """
        model = self._take()
        answer = None
        try:
            answer = model.ask(notice, self.timeout)
        except TimeoutError:
            raise ExtractionTimeout from None
        except (EOFError, OSError) as exc:
            raise ModelUnavailable("The model stopped. Retry later.") from exc
        finally:
            if answer is None:
                self._replace(model)
            else:
                self._idle.put(model)
        if "annotation" in answer:
            return Annotation.model_validate(answer["annotation"])
        error = REPORTED.get(answer["code"], ModelUnavailable)(answer["detail"])
        error.location = answer["location"]
        raise error

    def _take(self) -> _Model:
        deadline = monotonic() + IDLE_WAIT_SECONDS
        while True:
            try:
                model = self._idle.get(timeout=max(0, deadline - monotonic()))
            except Empty:
                raise Busy("The extractor is busy. Retry shortly.") from None
            if model.process.is_alive():
                return model
            self._replace(model)

    def _replace(self, model: _Model) -> None:
        model.kill()
        with self._guard:
            self._models.discard(model)
        if not self._stopped.is_set():
            logger.warning("A model process was stopped and is replaced")
            self._launch()

    def _launch(self) -> None:
        # Loading a model can take minutes, so no request waits for it.
        Thread(target=self._keep_starting, name="model-start", daemon=True).start()

    def _keep_starting(self) -> None:
        """Start one process and offer it when its model is loaded, retrying a failure."""
        delay = 1
        while True:
            model = None
            try:
                model = self._open()
                if model is None:
                    return
                if model.receive(self.start_timeout) == READY:
                    self._idle.put(model)
                    return
            except (TimeoutError, EOFError, OSError):
                pass
            if model:
                model.kill()
                with self._guard:
                    self._models.discard(model)
            if self._stopped.is_set():
                return
            logger.error("model_unavailable: a model process did not start, retry in %d s", delay)
            self._stopped.wait(delay)
            delay = min(delay * 2, MAX_RESTART_DELAY)

    def _open(self) -> _Model | None:
        """Start a process, or return None after stop.

        Raise OSError if the system refuses it, for example without free memory.
        """
        with self._guard:
            if self._stopped.is_set():
                return None
            ours, theirs = self._context.Pipe()
            process = self._context.Process(
                target=_serve, args=(self.load, theirs), name="smartnotice-model", daemon=True
            )
            try:
                process.start()
            except OSError:
                ours.close()
                raise
            finally:
                theirs.close()  # Otherwise the end of the process would go unnoticed.
            model = _Model(process, ours)
            self._models.add(model)
            return model
