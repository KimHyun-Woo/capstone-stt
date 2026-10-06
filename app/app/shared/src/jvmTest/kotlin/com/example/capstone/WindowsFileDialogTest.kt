package com.example.capstone

import com.example.capstone.presentation.file.WindowsFileDialog
import com.sun.jna.Platform
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlin.test.Test

/** Real COM smoke tests: catch incorrect GUIDs, vtable slots and native argument layouts. */
class WindowsFileDialogTest {
    @Test fun configureNativeOpenDialog() = verify(save = false)
    @Test fun configureNativeSaveDialog() = verify(save = true)

    private fun verify(save: Boolean) {
        if (!Platform.isWindows()) return
        val executor = Executors.newSingleThreadExecutor()
        try {
            executor.submit {
                WindowsFileDialog.verifyConfiguration(save, System.getProperty("user.dir"))
            }.get(10, TimeUnit.SECONDS)
        } finally {
            executor.shutdownNow()
        }
    }
}
