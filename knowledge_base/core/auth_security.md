---
title: Authentication and API security for Python web apps
source: https://owasp.org/www-project-top-ten/
tags: authentication, security, jwt, password, hashing, owasp, authorization
---
# Password storage
Never store plaintext passwords. Hash them with a slow, salted algorithm such as bcrypt or Argon2 (for example through the `passlib` or `argon2-cffi` packages) and compare hashes at login.

# Token-based authentication
A common pattern for JSON APIs is: the client posts credentials to a login endpoint, the server returns a signed token (for example a JWT created with `PyJWT`), and the client sends `Authorization: Bearer <token>` on later requests. Tokens should expire and the signing secret must come from an environment variable.

# Authorization
Check on every protected endpoint that the current user may access the specific resource (for example, that a task belongs to the user), not only that a user is logged in.

# Common risks
Validate all input, use parameterised queries through the ORM, restrict CORS origins, avoid leaking stack traces in responses, and keep secrets out of source code and logs.
