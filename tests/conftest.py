import tempfile
from pathlib import Path


def pytest_addoption(parser):
    parser.addoption("--cpp", action="store_true", help="test the ESPHome receiver in place of the one in Python")


def pytest_configure(config):
    if config.getoption("--cpp"):
        import cpp_receiver
        import uas.receiver

        # Before the tests import it
        cpp_receiver.PythonReceiver = uas.receiver.Receiver
        cpp_receiver.CppReceiver.dll = cpp_receiver.build(Path(tempfile.mkdtemp(prefix="uas-")))
        uas.receiver.Receiver = cpp_receiver.CppReceiver
