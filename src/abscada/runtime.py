"""The Runtime of a project: its variables, its services, and the way in for every order.

- ``tag_store``: samples, and the single sequence in which they change.
- ``acquisition``: one worker per connection, with its orders and its sessions.
- ``operations``: alarms, audit trail and recording.
- ``scripting`` and ``opcua_server``: other producers and consumers of the same store.
"""
from __future__ import annotations

from concurrent.futures import Future
from threading import Lock, Thread
import time
from .acquisition import ConnectionWorker, OrderRejected
from .i18n import tr
from .values import clean_text, coerce
from .security import SecurityService
from .tag_store import KEEP, Sample, TagStore

# Outcomes of orders kept until the main window takes them (see ``write_results``).
RESULTS = 1000


class Runtime:
    def __init__(self, project):
        project.validate()
        self.project = project
        from .project_languages import default_language, languages
        from .i18n import _read_settings
        self.language = default_language(project)
        if project.manifest.get('initial_language', 'project') in {'station', 'user'}:
            station = _read_settings().get('project_station_languages', {}).get(str(project.root.resolve()), default_language(project))
            if station in languages(project):
                self.language = station
        self.tags = project.tags()
        self.store = TagStore(self.tags)
        owned = {c["id"]: {} for c in project.connections}
        for name, tag in self.tags.items():
            if tag.get("binding"):
                owned[tag["binding"]["connection"]][name] = tag
        self._internal = [name for name, tag in self.tags.items() if not tag.get("binding")]
        self._workers = {c["id"]: ConnectionWorker(c, owned[c["id"]], self.store, project.root, self._order_result)
                         for c in project.connections}
        self._started = False
        from .storage import RuntimeLease
        self._lease = RuntimeLease(project.root / "runtime" / "runtime.lock")
        self._supervisor = None   # gives the lease back when a stop could not wait for everything
        self._results_lock = Lock()
        self._results = []
        from .scripting import ScriptService
        self.scripts = ScriptService(self)
        self.security = SecurityService(project)
        # Operator session of this station (HMI windows). OPC UA clients get their own.
        self.session = None
        from .operations import Operations, needed
        # With security or the OPC UA server on, the audit trail is required even without alarms.
        audited = self.security.enabled or project.opcua_server.get("enabled", False)
        self.operations = Operations(project, self.store, self.current) if needed(project, audited) else None
        self.opcua = None

    def set_language(self, code, *, persist=True):
        from .project_languages import languages
        if code not in languages(self.project):
            raise ValueError(f'Idioma de proyecto desconocido: {code}')
        self.language = code
        if persist and self.project.manifest.get('initial_language') in {'station', 'user'}:
            from .i18n import _read_settings, settings_path
            import json
            settings = _read_settings()
            settings.setdefault('project_station_languages', {})[str(self.project.root.resolve())] = code
            path = settings_path(); path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')

    # -- reading variables -------------------------------------------------
    def snapshot(self):
        return self.store.snapshot()

    def stale(self):
        """``{name: Sample}`` of what still holds a good value that has not been read again for too
        long, as the device left it when it went silent without closing the connection. They come
        as uncertain, with the reason: the value was good, and nobody knows whether it still is."""
        result = {}
        for worker in self._workers.values():
            with self.store.lock:
                now = time.monotonic()
                for name in worker.stale_names(now):
                    result[name] = self.store.samples[name]._replace(quality="uncertain", error=worker.stale_text(name, now))
        return result

    def current(self, names=None):
        """The samples of ``names`` as they can be trusted now: see ``stale``. A list in their
        order or, without ``names``, a dictionary of all of them."""
        stale = self.stale()
        if names is None:
            return {**self.store.snapshot(), **stale}
        samples = self.store.select(names)
        return [stale.get(name, sample) for name, sample in zip(names, samples)] if stale else samples

    def sample(self, name):
        """The current sample of one variable, without copying the whole store."""
        return self.store.sample(name)

    @property
    def revision(self):
        return self.store.revision

    def changes(self, since):
        """``(revision, names)``: the variables whose value, quality or error changed after
        revision ``since``. ``names`` is None when ``since`` is None or too old to know:
        the caller then refreshes everything."""
        return self.store.changes(since)

    def updates(self, since):
        """``(revision, samples, complete)`` of one instant: ``{name: Sample}`` of what changed
        after revision ``since``. ``complete`` is True when it holds every variable, because
        ``since`` is None or too old. A variable that changed several times appears once."""
        return self.store.updates(since)

    def subscribe(self, names, capacity=50_000):
        """Every change of ``names``, none merged, for a consumer that must see them all: see
        ``tag_store.Subscription``. Works also with the Runtime stopped. ``close()`` it."""
        unknown = [name for name in names if name not in self.tags]
        if unknown:
            raise ValueError(tr("{tag}: variable inexistente", tag=unknown[0]))
        return self.store.subscribe(names, capacity)

    def reading(self, name):
        """How recent a variable is and what is wrong with it: ``last_good`` is the last time it was
        read correctly even if it had not changed (None = never, or an internal variable) and
        ``last_change`` when its present value or quality appeared.

        ``cause`` is "" with a valid reading. Otherwise ``reason`` explains it and ``cause`` is
        one of: ``disconnected``; ``address`` (the device refuses it); ``no_answer`` (its last
        reading failed for another reason: a silent slave, a busy device); ``unread`` (not read yet
        in this connection); ``value`` (it answered with something that is not a value of its type);
        ``uncertain`` (the device itself doubts it); ``stale`` (good, but not read again for too
        long). Internal variables only have ``value`` and ``uncertain``."""
        with self.store.lock:
            monotonic, now = time.monotonic(), time.time()
            sample, binding = self.store.samples[name], self.tags[name].get("binding")
            worker = self._workers.get(binding["connection"]) if binding else None
            if worker:
                good, cause, address = worker.last_good_at(name), worker.cause(name, monotonic), worker.address_text(name)
            else:
                good, address = None, ""
                cause = {"good": "", "uncertain": "uncertain"}.get(sample.quality, "value")
            reason = sample.error
            if cause == "stale":
                reason = worker.stale_text(name, monotonic)
            return dict(name=name, connection=binding["connection"] if binding else "", address=address,
                        quality=sample.quality, cause=cause, reason=reason, last_change=sample.timestamp,
                        last_good=None if good is None else now - (monotonic - good))

    def invalid_names(self):
        """``{connection: [names]}``: its variables without a valid reading now, also those with
        a good value that has not been read again for too long. ``reading`` tells why. The
        internal ones that somebody has marked as not valid come under ""."""
        with self.store.lock:
            marked = [name for name in self._internal if self.store.samples[name].quality != "good"]
        result = {"": marked} if marked else {}
        for cid, worker in self._workers.items():
            with self.store.lock:
                result[cid] = worker.invalid_names(time.monotonic())
        return result

    # -- connections -------------------------------------------------------
    def status(self):
        return {cid: worker.status for cid, worker in self._workers.items() if worker.status}

    def diagnostics(self):
        """Per connection:

        - ``connected`` and for how long (``connected_ms``), ``reconnects``, ``connect_ms`` (last connection, with its preparation).
        - ``poll_ms``, ``cycle_ms`` (work of the last full cycle), ``cycle_p95_ms``,
          ``cycle_max_ms``, ``overruns`` (cycles longer than the period), ``errors`` of the
          last cycle and ``last_read`` (wall clock).
        - ``requests``: read requests really sent to the device in the last cycle;
          ``requests_total``: all of them, orders included, since the start (0 if its adapter
          does not count them); ``groups``: the functions they are divided into.
        - ``period_p50_ms``, ``period_p95_ms``, ``period_max_ms``: between starts of cycles.
        - ``age_ms``: of the oldest group of readings; ``without_data_ms``: time without any
          valid reading, 0 when there is.
        - ``order_p95_ms``, ``order_max_ms``: from asking for an order to having sent it.

        Percentiles and maxima cover the last 240 cycles or orders."""
        with self.store.lock:
            return {cid: worker.diagnostics() for cid, worker in self._workers.items()}

    def cycle_text(self, cid):
        """«ciclo 120 ms de 250 · 3 peticiones · 1 error» for a connection, or ""."""
        if cid not in self._workers:
            return ""
        with self.store.lock:
            values = self._workers[cid].diagnostics()
        if values["cycle_ms"] is None:
            return ""
        text = tr("ciclo {cycle} ms de {poll} · {requests} peticiones", cycle=round(values["cycle_ms"]),
                  poll=values["poll_ms"], requests=values["requests"])
        if values["errors"]:
            text += " · " + tr("{count} variables con error", count=values["errors"])
        if values["reconnects"]:
            text += " · " + tr("{count} reconexiones", count=values["reconnects"])
        return text

    # -- orders ------------------------------------------------------------
    def write_results(self):
        with self._results_lock:
            results, self._results = self._results, []
            return results

    def _order_result(self, order, ok, text, action):
        with self._results_lock:
            self._results.append((order.name, ok, text))
            del self._results[:-RESULTS]
        if self.operations:
            self.operations.audit(action, order.name, actor=order.actor, detail=f"{order.note} · {text}")

    def command(self, name, value, session, permission="operate", origin="hmi"):
        """Write requested by a person (HMI or OPC UA client): checks the permission of
        their session and records who asked for it. Scripts call ``write`` directly."""
        if not self.security.permits(session, permission):
            self.audit("write_denied", name, session, f"{origin}: {value}")
            raise PermissionError(tr("Sin permiso para esta orden: inicia sesión con un usuario autorizado"))
        self.security.touch(session)
        return self.write(name, value, actor=self.security.actor(session), origin=origin)

    def audit(self, action, target, session=None, detail=""):
        if self.operations:
            self.operations.audit(action, target, actor=self.security.actor(session), detail=detail)

    def login(self, name, password):
        try:
            session = self.security.login(name, password)
        except PermissionError as exc:
            if self.operations:
                self.operations.audit("login_failed", name or "", actor=name or "", detail=str(exc))
            raise
        self.session = session
        if self.project.manifest.get('initial_language') == 'user':
            account = self.security.store.find(session.user)
            preferred = (account or {}).get('language')
            if preferred in self.project.manifest.get('languages', ['es']):
                self.set_language(preferred, persist=False)
        self.audit("login", session.user, session)
        return session

    def logout(self, reason="logout"):
        session, self.session = self.session, None
        if session is not None:
            self.audit(reason, session.user, session)

    def refusal(self, name):
        """Why an order for ``name`` would be rejected now, or "" if it would be admitted: its
        connection is established and the device has answered with its datum since then, the last
        time included. The value may be of no use (NaN, uncertain...): writing is what puts it
        right. An order worked out from the present value needs ``value_problem`` to be empty too.
        Internal variables always admit orders."""
        binding = self.tags[name].get("binding")
        if not binding:
            return ""
        worker = self._workers.get(binding["connection"])
        if worker is None:
            return tr("Conexión no disponible; escritura descartada")
        with self.store.lock:
            return worker.refusal(name)

    def value_problem(self, name):
        """Why the present value of ``name`` is not to be trusted, or "" if it is good and recent."""
        sample, binding = self.sample(name), self.tags[name].get("binding")
        if sample.quality == "good":
            if not binding:
                return ""
            worker = self._workers[binding["connection"]]
            with self.store.lock:
                now = time.monotonic()
                return worker.stale_text(name, now) if worker.is_stale(name, now) else ""
        text = tr("Sin valor válido") if sample.quality == "bad" else tr("Valor incierto")
        return f"{text}: {sample.error}" if sample.error else text

    def accepts_writes(self, name):
        """An order for ``name`` would be admitted now (always true for internal variables)."""
        binding = self.tags[name].get("binding")
        if not binding:
            return True
        worker = self._workers.get(binding["connection"])
        if worker is None:
            return False
        with self.store.lock:
            return worker.accepts(name)

    def write(self, name, value, actor="", origin="script"):
        """Ask for an order. Raises ``OrderRejected`` (a ValueError) if it is not admitted; the
        Future it returns ends when the order has been sent, or with the reason it was not."""
        return self._order(name, value, actor, origin, release=False)

    def release(self, name, value, session=None, origin="hmi"):
        """Order that ends what a push button started (momentary, press and release). It needs no
        permission, room in the queue or good reading: whoever could start it must always be able
        to stop it. It does need the connection: without it, it is rejected and never sent later."""
        return self._order(name, value, self.security.actor(session), origin, release=True)

    def _order(self, name, value, actor, origin, release):
        tag = self.tags[name]
        if not tag.get("writable", False):
            raise ValueError(tr("Variable de solo lectura: {name}", name=name))
        value = coerce(value, tag["type"])
        detail = f"{origin}: {value}" + (" (liberación)" if release else "")
        # Noted before it can be sent: the trail reads requested, then sent, failed or rejected.
        if self.operations:
            self.operations.audit("write_requested", name, actor=actor, detail=detail)
        if tag.get("binding"):
            worker = self._workers.get(tag["binding"]["connection"])
            try:
                if worker is None:
                    raise OrderRejected(tr("Conexión no disponible; escritura descartada"))
                completion = worker.admit(name, value, release, actor, detail)
            except OrderRejected as exc:
                if self.operations:
                    self.operations.audit("write_rejected", name, actor=actor, detail=f"{detail} · {exc}")
                raise
        else:
            self.store.set_many([(name, value, "good", "")])
            completion = Future()
            completion.set_result(True)
        return completion

    def set_quality(self, name, quality, reason=""):
        """Quality of an internal variable, keeping its value, until the next write (which is good).
        Bound variables get their quality from their connection."""
        if self.tags[name].get("binding"):
            raise ValueError(tr("{name}: solo se puede cambiar la calidad de variables internas", name=name))
        if quality not in ("good", "uncertain", "bad"):
            raise ValueError(tr("Calidad desconocida: {quality}", quality=quality))
        self.store.set_many([(name, KEEP, quality, clean_text(reason, 500))])

    # -- lifecycle ---------------------------------------------------------
    def _threads(self):
        """What still communicates with equipment or writes to the project."""
        threads = [worker.thread for worker in self._workers.values() if worker.alive()]
        return threads + (self.operations.threads() if self.operations else [])

    def start(self):
        if self._started:
            return
        if self._threads() or (self.scripts.thread and self.scripts.thread.is_alive()):
            raise RuntimeError(tr("El runtime anterior sigue terminando"))
        if self._supervisor:
            self._supervisor.join()   # nothing is left alive: it is giving the lease back
            self._supervisor = None
        self._lease.acquire()
        self.store.set_many([(name, KEEP, "uncertain", "") for name, tag in self.tags.items() if tag.get("binding")])
        try:
            if self.operations:
                self.operations.start()
            for worker in self._workers.values():
                worker.start()
            self.scripts.start()
            if self.project.opcua_server.get("enabled"):
                from .opcua_server import OpcUaServer
                self.opcua = OpcUaServer(self)
                self.opcua.start()
            self._started = True
        except Exception:
            self.stop()
            raise

    def stop(self, timeout=5):
        self._started = False
        for worker in self._workers.values():
            worker.stop()
        errors = []

        def attempt(action, *args):
            try:
                action(*args)
            except Exception as exc:
                errors.append(exc)
        if self.opcua:
            attempt(self.opcua.stop, timeout)
            self.opcua = None
        attempt(self.logout, "runtime_stop_logout")
        attempt(self.scripts.stop, timeout)
        deadline = time.monotonic() + timeout
        for worker in self._workers.values():
            if worker.alive():
                worker.thread.join(max(0, deadline - time.monotonic()))
        unfinished = [worker for worker in self._workers.values() if worker.alive()]
        for worker in unfinished:
            worker.invalidate("uncertain", tr("Runtime detenido"))
        if unfinished:
            errors.append(TimeoutError(tr("La comunicación sigue terminando; no iniciar otro runtime")))
        if self.operations:
            attempt(self.operations.stop, timeout)
        self._release_project()
        if errors:
            raise TimeoutError("; ".join(str(exc) for exc in errors))

    def _release_project(self):
        """Give the project back as soon as nothing communicates or writes: now, or when the
        threads that did not finish in time do. Until then nobody else can start it, so no
        equipment has two masters and no archive two writers. A service that failed to stop but
        left nothing running does not keep it."""
        threads = self._threads()
        if not threads:
            self._lease.close()
        elif not (self._supervisor and self._supervisor.is_alive()):
            def wait():
                for thread in threads:
                    thread.join()
                self._lease.close()
            self._supervisor = Thread(target=wait, name="abscada-lease", daemon=True)
            self._supervisor.start()
