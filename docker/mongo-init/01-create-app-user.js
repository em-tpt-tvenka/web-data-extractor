// Runs once, automatically, only on a brand-new (empty) /data/db volume --
// docker-entrypoint-initdb.d scripts are skipped on every later restart.
// Creates the application's own least-privilege user (readWrite scoped to
// its one database only, no admin role) so the app never connects as root.
const appDb = process.env.MONGO_INITDB_DATABASE;

db.getSiblingDB(appDb).createUser({
  user: process.env.MONGO_APP_USERNAME,
  pwd: process.env.MONGO_APP_PASSWORD,
  roles: [{ role: "readWrite", db: appDb }],
});
