"""Move a saved ZIP to Windows Recycle Bin with permanent deletion disabled."""

from pathlib import Path
from stat import S_ISREG


# FOFX_RECYCLEONDELETE is missing from pywin32's generated shell constants.
RECYCLE_ON_DELETE = 0x00080000


def recycle_file(path: Path) -> None:
    """Recycle one regular file and require confirmation from Windows."""
    path = path.absolute()
    if not S_ISREG(path.lstat().st_mode):
        raise PermissionError("只能回收普通文件。")

    try:
        import pythoncom
        import pywintypes
        import winerror
        from win32com.server.exception import COMException
        from win32com.server.policy import DesignatedWrapPolicy
        from win32com.shell import shell, shellcon
    except ImportError as error:
        raise OSError("Windows 回收组件不可用。") from error

    class RecycleProgress:
        _com_interfaces_ = [shell.IID_IFileOperationProgressSink]
        _public_methods_ = [
            "StartOperations", "FinishOperations", "PreDeleteItem", "PostDeleteItem",
            "UpdateProgress", "ResetTimer", "PauseTimer", "ResumeTimer",
        ]

        def __init__(self):
            self.recycled = False

        def _ignore_progress(self, *_args):
            pass

        StartOperations = FinishOperations = UpdateProgress = _ignore_progress
        ResetTimer = PauseTimer = ResumeTimer = _ignore_progress

        def PreDeleteItem(self, flags, _item):
            if not flags & shellcon.TSF_DELETE_RECYCLE_IF_POSSIBLE:
                # The Python COM gateway turns this signed HRESULT into a veto.
                raise COMException(scode=winerror.E_ABORT)

        def PostDeleteItem(self, _flags, _item, hresult, recycled_item):
            self.recycled = hresult >= 0 and recycled_item is not None

    progress = RecycleProgress()
    operation = item = sink = None
    try:
        pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
        try:
            operation = pythoncom.CoCreateInstance(
                shell.CLSID_FileOperation, None, pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IFileOperation
            )
            operation.SetOperationFlags(RECYCLE_ON_DELETE | shellcon.FOF_NO_UI | shellcon.FOFX_EARLYFAILURE)
            item = shell.SHCreateItemFromParsingName(str(path), None, shell.IID_IShellItem)
            sink = pythoncom.WrapObject(DesignatedWrapPolicy(progress), shell.IID_IFileOperationProgressSink)
            operation.DeleteItem(item, sink)
            operation.PerformOperations()
            if operation.GetAnyOperationsAborted() or not progress.recycled or path.exists():
                raise PermissionError("Windows 未确认将文件移到回收站。")
        finally:
            # Release shell interfaces before leaving this request thread's COM apartment.
            operation = item = sink = None
            pythoncom.CoUninitialize()
    except (pywintypes.com_error, TypeError) as error:
        raise PermissionError("Windows 无法安全回收这个文件。") from error
