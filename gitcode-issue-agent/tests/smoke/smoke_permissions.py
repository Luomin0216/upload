"""Read-only smoke test of the deployed GitCode membership/permission APIs."""
import argparse
import json
import sys
from forge.config import GatewayError, env
from forge.gitcode.client import GitCode
from forge.gitcode.permissions import actor_valid, project_role, role_allows, PermissionResponseError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--admin", action="append", default=[], help="known maintainer or administrator")
    parser.add_argument("--member", action="append", default=[], help="known project member")
    parser.add_argument("--nonmember", action="append", default=[], help="real account known not to be a member")
    args = parser.parse_args()
    if not (args.admin and args.nonmember):
        parser.error("provide at least one known maintainer and one known nonmember")
    groups = [("can_fix",args.admin),("member",args.member),("non_member",args.nonmember)]
    names = [actor for _, actors in groups for actor in actors]
    if not all(actor_valid(actor) for actor in names) or len(set(names)) != len(names):
        parser.error("use distinct, valid GitCode login names")
    if env("MODE") != "real" or not env("PROJECT") or not env("GITCODE_TOKEN"):
        parser.error("MODE=real, PROJECT and GITCODE_TOKEN must be configured")
    api = GitCode(None,False)
    failed = False
    for expected, actors in groups:
        for actor in actors:
            try:
                permission = api.member_permission(env("PROJECT"),actor)
                role = project_role(permission,actor)
                allowed = {mode:role_allows(role,mode) for mode in ("consult","plan","fix")}
                ok = (allowed["fix"] if expected=="can_fix" else
                      allowed["consult"] if expected=="member" else role=="non_member")
                metadata = ({k: str(permission[k])[:100] for k in ("role_name","role_name_cn","permission","access_level") if k in permission}
                            if isinstance(permission,dict) else {})
                print(json.dumps({"user":actor,"expected":expected,"role":role,**metadata,
                                  "allowed":allowed,"result":"PASS" if ok else "FAIL"},ensure_ascii=False))
                failed |= not ok
            except (GatewayError,PermissionResponseError) as ex:
                print(json.dumps({"user":actor,"expected":expected,"result":"ERROR","error":str(ex)},ensure_ascii=False))
                failed = True
    print("PERMISSION SMOKE FAILED — keep allowlist mode" if failed else "PERMISSION SMOKE PASSED (read-only)")
    return 1 if failed else 0


if __name__=="__main__":
    sys.exit(main())
