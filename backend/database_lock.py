"""Bloqueo cooperativo Linux sobre el inode de la base, compartido por proceso."""
import fcntl
import os
import threading
import weakref


class DatabaseLockedError(RuntimeError):
    pass


_registry = weakref.WeakValueDictionary()
_instances = weakref.WeakSet()
_mutex = threading.Lock()


def _after_fork():
    global _registry, _instances, _mutex
    for lock in list(_registry.values()):
        if lock.fd is not None:
            os.close(lock.fd)
            lock.fd = None
    _registry = weakref.WeakValueDictionary()
    _instances = weakref.WeakSet()
    _mutex = threading.Lock()


os.register_at_fork(after_in_child=_after_fork)


class _Instance:
    def __init__(self, path):
        self.path = path


def registrar_instancia(path):
    """Evita dos aplicaciones independientes dentro del mismo proceso."""
    path = os.path.realpath(os.path.abspath(path))
    with _mutex:
        for instancia in _instances:
            try:
                igual = os.path.samefile(path, instancia.path)
            except FileNotFoundError:
                igual = path == instancia.path
            if igual:
                raise DatabaseLockedError(
                    'Local AI ya está utilizando esta base de datos. '
                    'Cierra la instancia activa antes de iniciar otra.'
                )
        instancia = _Instance(path)
        _instances.add(instancia)
        return instancia


class DatabaseLock:
    def __init__(self, fd, identity):
        self.fd = fd
        self.identity = identity

    def __del__(self):
        fd = getattr(self, 'fd', None)
        if fd is not None:
            self.fd = None
            os.close(fd)

    def verificar(self, path):
        if self.fd is None:
            raise DatabaseLockedError('El bloqueo no pertenece a este proceso.')
        stat = os.stat(path)
        if (stat.st_dev, stat.st_ino) != self.identity:
            raise DatabaseLockedError('El archivo de la base cambió durante su uso.')


def adquirir(path):
    """Devuelve (bloqueo, recién adquirido); alias con el mismo inode coinciden."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        stat = os.fstat(fd)
        identity = stat.st_dev, stat.st_ino
        with _mutex:
            existente = _registry.get(identity)
            if existente is not None:
                os.close(fd)
                return existente, False
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise DatabaseLockedError(
                    'Local AI ya está utilizando esta base de datos. '
                    'Cierra la instancia activa antes de iniciar otra.'
                ) from exc
            lock = DatabaseLock(fd, identity)
            _registry[identity] = lock
            return lock, True
    except BaseException:
        os.close(fd)
        raise
