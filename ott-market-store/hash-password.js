// Admin password ka hash banata hai, taaki Render par asli password rakhna hi na pade.
// Chalao:  npm run hash-password
// Phir password type karke Enter dabao. Jo hash mile, use Render mein
// ADMIN_PASSWORD_HASH naam se set karo. Password kisi ko mat bhejo.
const crypto = require('crypto');
const readline = require('readline');

const rl = readline.createInterface({ input: process.stdin, output: process.stderr });
rl.question('Apna naya admin password likho (kam se kam 16 character): ', (password) => {
  rl.close();
  if (!password || password.length < 16) {
    console.error('Password kam se kam 16 character ka rakho. Dobara try karo.');
    process.exit(1);
  }
  const salt = crypto.randomBytes(16);
  const hash = crypto.scryptSync(password, salt, 64, { N: 16384, r: 8, p: 1 });
  console.log(`scrypt$${salt.toString('hex')}$${hash.toString('hex')}`);
});
