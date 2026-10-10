package com.example.capstone.presentation.file

import com.sun.jna.Function
import com.sun.jna.Memory
import com.sun.jna.Native
import com.sun.jna.Pointer
import com.sun.jna.WString
import com.sun.jna.platform.win32.COM.COMUtils
import com.sun.jna.platform.win32.Guid
import com.sun.jna.platform.win32.Ole32
import com.sun.jna.platform.win32.WinNT.HRESULT
import com.sun.jna.ptr.IntByReference
import com.sun.jna.ptr.PointerByReference
import com.sun.jna.win32.StdCallLibrary
import java.io.File
import java.lang.ref.Reference

/** Windows Common Item Dialog. All COM objects belong to the calling STA thread. */
internal object WindowsFileDialog {
    fun select(owner: Pointer?, save: Boolean, suggestedName: String?, directory: String?): File? =
        withDialog(save, suggestedName, directory) { dialog ->
            val result = dialog.invoke(3, owner) // IModalWindow.Show
            if (result == 0x800704C7.toInt()) return@withDialog null // ERROR_CANCELLED
            check(result)
            val item = PointerByReference()
            check(dialog.invoke(20, item)) // IFileDialog.GetResult
            ComObject(item.value).use { shellItem ->
                val path = PointerByReference()
                check(shellItem.invoke(5, 0x80058000.toInt(), path)) // SIGDN_FILESYSPATH
                try {
                    File(path.value.getWideString(0))
                } finally {
                    Ole32.INSTANCE.CoTaskMemFree(path.value)
                }
            }
        }

    /** Configures the real OS objects without displaying a dialog, for Windows ABI smoke tests. */
    internal fun verifyConfiguration(save: Boolean, directory: String?) {
        withDialog(save, if (save) "전사 검증.txt" else null, directory) { dialog ->
            val options = IntByReference()
            check(dialog.invoke(10, options))
            check(options.value and 0x40 != 0) { "File dialog must return filesystem paths" }
        }
    }

    private fun <T> withDialog(save: Boolean, name: String?, directory: String?, action: (ComObject) -> T): T {
        // Dedicated thread: never reuse a JVM/Swing thread that may already use another COM apartment.
        check(Ole32.INSTANCE.CoInitializeEx(null, 2 or 4).toInt())
        try {
            val result = PointerByReference()
            val clsid = Guid.CLSID(if (save) "{C0B4E2F3-BA21-4773-8DBA-335EC946EB8B}" else "{DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7}")
            val iid = Guid.IID(if (save) "{84BCCD23-5FDE-4CDB-AEA4-AF64B83D78AB}" else "{D57C7288-D4AD-4768-BE02-9D969532D960}")
            check(Ole32.INSTANCE.CoCreateInstance(clsid, null, 1, iid, result).toInt())
            return ComObject(result.value).use { dialog ->
                val options = IntByReference()
                check(dialog.invoke(10, options))
                // FORCEFILESYSTEM, PATHMUSTEXIST, NOCHANGEDIR; single file; native overwrite prompt.
                val flags = 0x40 or 0x800 or 0x8 or if (save) (0x2 or 0x4) else 0x1000
                check(dialog.invoke(9, (options.value or flags) and 0x200.inv()))
                val label = wide(if (save) "텍스트 (*.txt)" else "PCM WAV (*.wav)")
                val pattern = wide(if (save) "*.txt" else "*.wav")
                val filter = Memory((Native.POINTER_SIZE * 2).toLong())
                filter.setPointer(0, label)
                filter.setPointer(Native.POINTER_SIZE.toLong(), pattern)
                try {
                    check(dialog.invoke(4, 1, filter)) // COMDLG_FILTERSPEC array (one entry)
                    check(dialog.invoke(5, 1))
                    check(dialog.invoke(17, WString(if (save) "전사 텍스트 내보내기" else "음성 파일 선택 · PCM WAV")))
                    if (save) {
                        check(dialog.invoke(22, WString("txt")))
                        name?.let { check(dialog.invoke(15, WString(it))) }
                    }
                    directory?.takeIf { File(it).isDirectory }?.let { setFolder(dialog, it) }
                    action(dialog)
                } finally {
                    // Keep strings and their pointer array alive throughout the modal call.
                    Reference.reachabilityFence(label)
                    Reference.reachabilityFence(pattern)
                    filter.close()
                    pattern.close()
                    label.close()
                }
            }
        } finally {
            Ole32.INSTANCE.CoUninitialize()
        }
    }

    private fun setFolder(dialog: ComObject, path: String) {
        val item = PointerByReference()
        val result = shell.SHCreateItemFromParsingName(WString(path), null,
            Guid.IID("{43826D1E-E718-42EE-BC55-A1E261C37BFE}"), item)
        if (result.toInt() < 0) return // Remembered folder may have disappeared.
        ComObject(item.value).use { dialog.invoke(12, it.pointer) }
    }

    private fun wide(value: String) = Memory(((value.length + 1) * Native.WCHAR_SIZE).toLong()).apply {
        setWideString(0, value)
    }

    private fun check(result: Int) = COMUtils.checkRC(HRESULT(result))

    private class ComObject(val pointer: Pointer) : AutoCloseable {
        fun invoke(slot: Int, vararg arguments: Any?): Int {
            val address = pointer.getPointer(0).getPointer((slot * Native.POINTER_SIZE).toLong())
            return Function.getFunction(address, Function.ALT_CONVENTION).invokeInt(arrayOf(pointer, *arguments))
        }
        override fun close() { invoke(2) } // IUnknown.Release
    }

    private interface ShellFactory : StdCallLibrary {
        fun SHCreateItemFromParsingName(path: WString, context: Pointer?, iid: Guid.IID, result: PointerByReference): HRESULT
    }
    private val shell: ShellFactory by lazy { Native.load("shell32", ShellFactory::class.java) }
}
