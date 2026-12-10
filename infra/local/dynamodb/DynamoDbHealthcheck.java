import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.Socket;

public class DynamoDbHealthcheck {
    public static void main(String[] args) {
        try (Socket socket = new Socket()) {
            socket.connect(new InetSocketAddress("127.0.0.1", 8000), 1000);
        } catch (IOException exception) {
            System.exit(1);
        }
    }
}
