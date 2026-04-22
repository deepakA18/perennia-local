import { address } from '@solana/kit';

const MEMO_PROGRAM_ADDRESS = address('MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr');

type MemoInput = string | Uint8Array | ArrayBuffer;

function toMemoBytes(memo: MemoInput): Uint8Array {
  if (typeof memo === 'string') {
    return new TextEncoder().encode(memo);
  }

  if (memo instanceof Uint8Array) {
    return memo;
  }

  return new Uint8Array(memo);
}

export function getAddMemoInstruction({ memo }: { memo: MemoInput }) {
  return {
    programAddress: MEMO_PROGRAM_ADDRESS,
    accounts: [],
    data: toMemoBytes(memo),
  };
}
