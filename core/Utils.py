import re
from typing import List


_regattr = re.compile('[A-Z]{3}')

class DummyList(list):
    def __init__(self, list: List[int]):
        super().__init__(list)

    def __contains__(self, o: object) -> bool:
        if type(o) is set:
            for x in self:
                if x in o: return True
            return False
        return super().__contains__(o)

def parseCondition(cond: str):
    # 新版数据用 H/L 前缀表示高/低属性，如 HAGE>79、LCHR<0
    cond = re.sub(r'\b[HL](?=[A-Z]{3}\b)', '', str(cond))
    cond2 = _regattr.sub(lambda m: f'getattr(x, "{m.group()}")', cond.replace('ATLT','TLT').replace('AEVT','AVT')).replace('?[', ' in DummyList([').replace('![', 'not in DummyList([').replace(']', '])').replace('|',' or ')
    for _ in range(20):
        try:
            func = eval(f'lambda x: {cond2}')
            func.__doc__ = cond2
            return func
        except Exception:
            cond2 += ')'
    raise ValueError(f"无法解析条件：{cond}")


class Utils:
    """工具类，提供静态方法"""
    
    @staticmethod
    def parseCondition(cond: str):
        return parseCondition(cond)