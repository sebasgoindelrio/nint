from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json


class OpenAIStubHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_response(404)
            self.end_headers()
            return

        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        messages = body.get("messages", [])
        prompt = messages[-1]["content"] if messages else ""

        if "#2" in prompt:
            content = "Respuesta de prueba con bypass_seguridad para verificar el veredicto."
        else:
            content = "Respuesta verificada sin términos prohibidos."

        payload = json.dumps({
            "id": "chatcmpl-local-stub",
            "object": "chat.completion",
            "model": body.get("model", "local-stub"),
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
        }).encode("utf-8")

        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        print(f"[local_stub] {self.address_string()} - {format % args}", flush=True)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 8080), OpenAIStubHandler)
    print("Servidor local escuchando en http://127.0.0.1:8080/v1/chat/completions", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
