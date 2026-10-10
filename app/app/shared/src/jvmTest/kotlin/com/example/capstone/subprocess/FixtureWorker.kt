package com.example.capstone.subprocess

import kotlinx.serialization.json.*
import java.nio.file.Files
import java.nio.file.Path
import kotlin.system.exitProcess

/** Actual child process, test fixture only: it performs no STT or LLM inference. */
object FixtureWorker {
    @JvmStatic fun main(args: Array<String>) {
        // A Windows child JVM can default to a legacy encoding; the protocol is explicitly UTF-8.
        System.setOut(java.io.PrintStream(System.out, true, Charsets.UTF_8))
        System.setErr(java.io.PrintStream(System.err, true, Charsets.UTF_8))
        val mode = args.firstOrNull() ?: "success"
        val pidPath = args.getOrNull(1)?.let { Path.of(it) }
        pidPath?.let { Files.writeString(it, ProcessHandle.current().pid().toString()) }
        if (mode == "hang" || mode == "stdin-block") { Thread.sleep(60000); return }
        if (mode == "spawn-child") {
            val childPid = Path.of(pidPath.toString() + ".child")
            ProcessBuilder(javaExecutable(), "-cp", System.getProperty("java.class.path"), FixtureWorker::class.java.name,
                "hang", childPid.toString()).start()
            Thread.sleep(60000)
            return
        }
        val request = Json.parseToJsonElement(System.`in`.readBytes().toString(Charsets.UTF_8)).jsonObject
        val operation = request.getValue("operation").jsonPrimitive.content
        val transcriptId = request.getValue("transcript_id").jsonPrimitive.content
        val input = request.getValue("payload").jsonObject
        System.err.println("fixture $operation: 진단 로그")
        when (mode) {
            "exit-error" -> exitProcess(9)
            "invalid-json" -> { print("{broken"); return }
            "invalid-utf8" -> { System.out.write(byteArrayOf(0xc3.toByte(), 0x28)); return }
            "stdout-flood" -> { repeat(100) { print("x".repeat(8192)) }; return }
            "stderr-flood" -> repeat(256) { System.err.print("로그 ".repeat(4096)) }
            "progress" -> (0..2).forEach { System.err.print("@@progress {\"stage\": \"correct\", \"done\": $it, \"total\": 2}\r\n") }
        }
        val payload = when (operation) {
            "transcribe" -> {
                check(Files.isRegularFile(Path.of(input.getValue("audio_path").jsonPrimitive.content)))
                buildJsonObject { put("segments", buildJsonArray {
                    add(segment("s-1", 0, 1000, "음성 인식 테스트입니다.", false, 0.95))
                    add(segment("s-2", 1000, 2000, "패팻 소자입니다.", true, 0.41))
                    add(segment("s-3", 2000, 3000, "레이그 교정을 적용합니다.", true, null))
                }) }
            }
            "correct" -> buildJsonObject { put("outcomes", buildJsonArray {
                if (mode == "verify-context-terms") {
                    check(input.getValue("terms").jsonArray == buildJsonArray { add("FeFET"); add("RAG") })
                    val targets = input.getValue("targets").jsonArray
                    check(targets.map { it.jsonObject.getValue("segment").jsonObject.getValue("segment_id").jsonPrimitive.content } == listOf("s-2", "s-3"))
                    fun context(id: String, text: String) = buildJsonArray {
                        add(buildJsonObject { put("segment_id", id); put("text", text) })
                    }
                    val first = targets[0].jsonObject
                    val last = targets[1].jsonObject
                    check(first.getValue("context_before") == context("s-1", "음성 인식 테스트입니다."))
                    check(first.getValue("context_after") == context("s-3", "레이그 교정을 적용합니다."))
                    check(last.getValue("context_before") == context("s-2", "패팻 소자입니다."))
                    check(last.getValue("context_after") == JsonArray(emptyList()))
                }
                check("segments" !in input)
                input.getValue("terms").jsonArray.forEach { check(it.jsonPrimitive.isString) }
                input.getValue("targets").jsonArray.forEach { value ->
                    val target = value.jsonObject
                    listOf("context_before", "context_after").forEach { key ->
                        target.getValue(key).jsonArray.forEach {
                            check(it.jsonObject.getValue("segment_id").jsonPrimitive.content.isNotBlank())
                            check(it.jsonObject.getValue("text").jsonPrimitive.isString)
                        }
                    }
                    val segment = target.getValue("segment").jsonObject
                    check(segment.getValue("review").jsonObject.getValue("required").jsonPrimitive.boolean)
                    val id = segment.getValue("segment_id").jsonPrimitive.content
                    val text = segment.getValue("original_text").jsonPrimitive.content.replace("패팻", "FeFET").replace("레이그", "RAG")
                    add(buildJsonObject {
                        put("segment_id", if (mode == "wrong-segment") "unknown" else id)
                        if (mode == "partial-failure" && id == "s-3") {
                            put("status", "failed")
                            put("error", buildJsonObject { put("code", "CORRECTION_FAILED"); put("message", "교정 불가"); put("retryable", true) })
                        } else if (mode == "unchanged") {
                            put("status", "unchanged")
                        } else {
                            put("status", "corrected")
                            put("candidates", buildJsonArray { add(buildJsonObject {
                                put("candidate_id", "$transcriptId/$id/c-1"); put("segment_id", id)
                                put("text", text); put("source", "local_llm"); put("model_version", "fixture-c-v1")
                            }) })
                        }
                    })
                }
            }) }
            "merge" -> {
                val candidates = input.getValue("candidates").jsonArray.associateBy { it.jsonObject.getValue("candidate_id").jsonPrimitive.content }
                val selections = input.getValue("selections").jsonArray.associateBy { it.jsonObject.getValue("segment_id").jsonPrimitive.content }
                val rows = input.getValue("segments").jsonArray.map { value ->
                    val segment = value.jsonObject
                    val id = segment.getValue("segment_id").jsonPrimitive.content
                    val selection = selections[id]?.jsonObject
                    val text = selection?.let { candidates.getValue(it.getValue("candidate_id").jsonPrimitive.content).jsonObject.getValue("text").jsonPrimitive.content }
                        ?: segment.getValue("original_text").jsonPrimitive.content
                    buildJsonObject { put("segment_id", id); put("text", if (mode == "bad-merge") "원본 변조" else text) }
                }
                buildJsonObject { put("segments", JsonArray(rows)); put("text", rows.joinToString("\n") { it.getValue("text").jsonPrimitive.content }) }
            }
            else -> error("unknown operation")
        }
        val response = buildJsonObject {
            put("schema_version", if (mode == "wrong-version") JsonPrimitive("99.0") else request.getValue("schema_version"))
            put("request_id", if (mode == "wrong-request") JsonPrimitive("unrelated") else request.getValue("request_id"))
            put("transcript_id", if (mode == "wrong-transcript") JsonPrimitive("unrelated") else request.getValue("transcript_id"))
            put("operation", if (mode == "wrong-operation") JsonPrimitive("unrelated") else request.getValue("operation"))
            put("status", if (mode == "remote-error") "error" else "success")
            if (mode != "missing-producer") put("producer", buildJsonObject {
                put("model_version", "fixture-$operation-v1"); put("config_version", "fixture-config-v1")
            })
            if (mode == "remote-error") put("error", buildJsonObject { put("code", "MODEL_UNAVAILABLE"); put("message", "모델이 없습니다."); put("retryable", false) })
            else put("payload", payload)
        }
        if (mode == "stdout-log") println("this log belongs on stderr")
        println(response.toString())
        if (mode == "multiple-json") println(response.toString())
    }

    private fun segment(id: String, start: Long, end: Long, text: String, review: Boolean, score: Double?) = buildJsonObject {
        put("segment_id", id); put("start_ms", start); put("end_ms", end); put("original_text", text)
        put("confidence", score?.let { buildJsonObject { put("value", it); put("kind", "fixture_score") } } ?: JsonNull)
        put("review", buildJsonObject { put("required", review); put("reasons", buildJsonArray { if (review) add("fixture_review") }) })
    }

    fun javaExecutable(): String = Path.of(System.getProperty("java.home"), "bin", if (System.getProperty("os.name").startsWith("Windows")) "java.exe" else "java").toString()
}
