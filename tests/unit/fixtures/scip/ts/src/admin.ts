import { User } from "./order";

export function renameUser(user: User) {
  user.save();
}
