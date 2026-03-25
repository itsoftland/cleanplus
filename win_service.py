# biometric/win_service.py
import win32event, win32service, win32serviceutil, servicemanager
import threading, asyncio, signal, sys, time

from .config import CFG
from .core import BiometricServer
from .logging_ext import EnhancedLogger

class BiometricWinService(win32serviceutil.ServiceFramework):
    _svc_name_ = "BiometricServer"
    _svc_display_name_ = "Biometric Server"
    _svc_description_ = "Headless biometric server that accepts device logs on port {} and posts to ERP.".format(CFG.PORT)

    def __init__(self, args):
        win32serviceutil.ServiceFramework.__init__(self, args)
        # Windows service stop event
        self.hWaitStop = win32event.CreateEvent(None, 0, 0, None)
        # Our own stop flag
        self._stop_requested = threading.Event()
        self._thread = None

    def SvcDoRun(self):
        servicemanager.LogInfoMsg("BiometricServer: service starting")
        # Run the asyncio server in a worker thread so we can respond to stop quickly
        self._thread = threading.Thread(target=self._run_asyncio_server, name="biometric-service-thread", daemon=True)
        self._thread.start()

        # Wait for Windows stop event
        win32event.WaitForSingleObject(self.hWaitStop, win32event.INFINITE)
        self._stop_requested.set()
        servicemanager.LogInfoMsg("BiometricServer: service stopping")

        # Give the thread a moment to finish
        if self._thread:
            self._thread.join(timeout=30.0)
        servicemanager.LogInfoMsg("BiometricServer: service stopped")

    def SvcStop(self):
        # Tell SCM we're stopping
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        # Fire the Windows event to unblock SvcDoRun
        win32event.SetEvent(self.hWaitStop)

    def _run_asyncio_server(self):
        """
        Create an event loop, start BiometricServer, and keep it alive until _stop_requested is set.
        """
        asyncio.set_event_loop(asyncio.new_event_loop())
        loop = asyncio.get_event_loop()

        async def main():
            logger = EnhancedLogger()  # no GUI
            server = BiometricServer(CFG.HOST, CFG.PORT, logger)
            await server.start_server()

            # Graceful stop hooks
            stop_event = asyncio.Event()

            def request_stop(*_):
                stop_event.set()

            try:
                for sig in (signal.SIGINT, signal.SIGTERM):
                    try:
                        loop.add_signal_handler(sig, request_stop)
                    except NotImplementedError:
                        pass

                # Wait until either Windows thread says stop, or we get a signal
                while not self._stop_requested.is_set() and not stop_event.is_set():
                    await asyncio.sleep(0.5)

            finally:
                await server.stop_server()

        try:
            loop.run_until_complete(main())
        finally:
            loop.stop()
            loop.close()

if __name__ == '__main__':
    win32serviceutil.HandleCommandLine(BiometricWinService)
