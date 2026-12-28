import com.icegreen.greenmail.Managers;
import com.icegreen.greenmail.mail.MailAddress;
import com.icegreen.greenmail.smtp.SmtpManager;
import com.icegreen.greenmail.smtp.SmtpState;
import com.icegreen.greenmail.smtp.auth.UsernameAuthentication;
import com.icegreen.greenmail.util.GreenMail;
import com.icegreen.greenmail.util.ServerSetup;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Set;

/** One in-memory GreenMail instance per branch. Its parent owns the stdin pipe. */
public final class LocalMailbox extends GreenMail {
    private LocalMailbox(Set<String> users, String reject) {
        super(new ServerSetup[] {
            new ServerSetup(0, "127.0.0.1", "smtp"),
            new ServerSetup(0, "127.0.0.1", "imap")
        });
        // start() creates the protocol services with this shared, isolated store.
        managers = new Managers() {
            private final SmtpManager smtp = new SmtpManager(getImapHostManager(), getUserManager()) {
                @Override
                public String checkSender(SmtpState state, MailAddress from) {
                    if (!(state.getAuthenticationState() instanceof UsernameAuthentication auth))
                        return "530 5.7.0 Authentication required";
                    return from != null && auth.getUsername().equals(from.getEmail())
                        ? null : "553 5.7.1 Sender does not match login";
                }

                @Override
                public String checkRecipient(SmtpState state, MailAddress to) {
                    if (!users.contains(to.getEmail())) return "550 5.1.1 Unknown pilot mailbox";
                    return reject.equals(to.getEmail()) ? "550 5.7.1 Test delivery refused" : null;
                }
            };

            @Override
            public SmtpManager getSmtpManager() { return smtp; }
        };
    }

    public static void main(String[] args) throws Exception {
        if (args.length < 2) throw new IllegalArgumentException("Expected rejection target and users");
        Set<String> users = Set.of(Arrays.copyOfRange(args, 1, args.length));
        if ((!args[0].equals("-") && !users.contains(args[0])) ||
                users.stream().anyMatch(u -> !u.matches("[a-zA-Z0-9._+-]+@[a-zA-Z0-9.-]+[.]test")))
            throw new IllegalArgumentException("Only provisioned .test addresses are allowed");
        BufferedReader input = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.US_ASCII));
        LocalMailbox mail = new LocalMailbox(users, args[0]);
        try {
            for (int i = 1; i < args.length; i++) {
                String password = input.readLine();
                if (password == null || password.isBlank())
                    throw new IllegalArgumentException("Missing test password");
                mail.setUser(args[i], args[i], password);
            }
            mail.start();
            System.out.printf("READY %d %d%n", mail.getSmtp().getPort(), mail.getImap().getPort());
            System.out.flush();
            while (input.readLine() != null) { /* EOF releases this branch's servers. */ }
        } finally {
            mail.stop();
        }
    }
}
